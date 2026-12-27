"""scripts/ci/check_sec_fetch_limiter.py (SYSTEMS.md #1), run as CI runs it: a sec.gov fetch outside the ONE machine-wide
budget (common/sec_rate.py, 2 req/s in total; founder 2026-11-17) fails the lint step."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "scripts"
    / "ci"
    / "check_sec_fetch_limiter.py"
)

CI_ROOTS = [
    "pipeline",
    "data-team",
    "scripts",
    "mind",
    "apps",
    ".github/scripts",
    "doc",
]

pytestmark = pytest.mark.unit


def run(tmp_path: Path, source: str, baseline: str = "") -> subprocess.CompletedProcess:
    script = tmp_path / SCRIPT.name
    shutil.copy(SCRIPT, script)
    (tmp_path / "sec_fetch_limiter_baseline.txt").write_text(baseline)
    (tmp_path / "pkg").mkdir(exist_ok=True)
    (tmp_path / "pkg" / "m.py").write_text(source)
    return subprocess.run(
        [sys.executable, str(script), "pkg"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
    )


# The shape of data-team/tags/line_map/tools/face_caption.py `_fetch`: a per-process sleep, then urlopen. The sleep alone
# adds up across processes; only the sec_pace.wait() call puts it in the shared budget.
FACE_CAPTION = """import time, urllib.request
import sec_pace

_last = [0.0]


def _fetch(url, agent):
    time.sleep(max(0.0, _last[0] + 2 - time.monotonic()))
    sec_pace.wait()
    _last[0] = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': agent}), timeout=90) as r:
        return r.read().decode('utf-8', 'replace')


BASE = "https://www.sec.gov/Archives/edgar/data"
"""
PRIVATE_SLEEP = FACE_CAPTION.replace("    sec_pace.wait()\n", "")


def test_a_private_sleep_loop_fails_with_file_and_line(tmp_path):
    result = run(tmp_path, PRIVATE_SLEEP)
    assert result.returncode == 1, result.stdout
    assert "pkg/m.py:10: urllib.request.urlopen" in result.stdout


def test_the_same_fetch_behind_the_shared_budget_passes(tmp_path):
    result = run(tmp_path, FACE_CAPTION)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "from urllib.request import urlopen\nurlopen('https://www.sec.gov/x')\n",
        "import requests as rq\nrq.get('https://efts.sec.gov/LATEST/search-index')\n",
        "import httpx\nhttpx.Client().get('https://data.sec.gov/x')\n",
        "import subprocess\nsubprocess.run(['curl', '-s', 'https://data.sec.gov/x'])\n",
        "import os\nos.system('wget https://www.sec.gov/x')\n",
        # a comment or string naming the limiter is not a call to it
        "import httpx\n# TODO sec_rate.wait()\nhttpx.get('https://www.sec.gov/x')\n",
        # its own rate on the SEC lock file
        (
            "from scrooner_pipeline.common.rate_limiter import CrossProcessRateLimiter\n"
            "LIM = CrossProcessRateLimiter(4.0, '/tmp/scrooner_sec_rate_limiter.lock')\n"
        ),
    ],
)
def test_unshared_fetches_fail(tmp_path, source):
    result = run(tmp_path, source)
    assert result.returncode == 1, result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "from scrooner_pipeline.common.sec_client import SECClient\nSECClient().get('https://data.sec.gov/x')\n",
        "from scrooner_pipeline.common import sec_rate as sr\nsr.fetch('https://www.sec.gov/x')\n",
        "import httpx\nhttpx.post('https://example.supabase.co/storage')\n",
        '"""Tests mock https://www.sec.gov/ and never call urlopen()."""\nURL = "https://www.sec.gov/x"\n',
    ],
)
def test_shared_or_unrelated_code_passes(tmp_path, source):
    result = run(tmp_path, source)
    assert result.returncode == 0, result.stdout


def test_the_baseline_is_a_count_so_one_more_call_fails(tmp_path):
    source = "import httpx\nhttpx.get('https://www.sec.gov/a')\n"
    assert run(tmp_path, source, "pkg/m.py 1\n").returncode == 0
    grown = run(
        tmp_path, source + "httpx.get('https://www.sec.gov/b')\n", "pkg/m.py 1\n"
    )
    assert grown.returncode == 1, grown.stdout


def test_a_path_with_no_python_files_fails(tmp_path):
    script = tmp_path / SCRIPT.name
    shutil.copy(SCRIPT, script)
    (tmp_path / "sec_fetch_limiter_baseline.txt").write_text("")
    result = subprocess.run(
        [sys.executable, str(script), "no_such_dir"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout


def test_the_repository_passes_with_the_ci_arguments():
    repo = SCRIPT.parents[2]
    result = subprocess.run(
        [sys.executable, "scripts/ci/check_sec_fetch_limiter.py"] + CI_ROOTS,
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout
