"""scripts/ci/check_dup_module_names.py, run as CI runs it: a second module-level binding fails the lint step."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ci" / "check_dup_module_names.py"

pytestmark = pytest.mark.unit


def run(
    tmp_path: Path, source: str, baseline: str = "", args: tuple[str, ...] = ("pkg",)
) -> subprocess.CompletedProcess:
    script = tmp_path / SCRIPT.name
    shutil.copy(SCRIPT, script)
    (tmp_path / "dup_module_names_baseline.txt").write_text(baseline)
    (tmp_path / "pkg").mkdir(exist_ok=True)
    (tmp_path / "pkg" / "m.py").write_text(source)
    return subprocess.run([sys.executable, str(script), *args], cwd=tmp_path, capture_output=True, text=True)


@pytest.mark.parametrize(
    "source",
    [
        "X = 1\nX = 2\n",
        "X: int = 1\nX = 2\n",
        "a, X = 1, 2\nX = 3\n",
        "def X():\n    pass\nX = 2\n",
        "X = 1\ndef X():\n    pass\n",
        "class X:\n    pass\nclass X:\n    pass\n",
        "def _column():\n    pass\ndef _column():\n    pass\n",
        "X = 1\nif Y:\n    X = 2\n",
        "if Y:\n    X = 1\nelse:\n    X = 2\nX = 3\n",
        "try:\n    X = 1\nexcept E:\n    pass\nfinally:\n    X = 2\n",
        'X = 1\nX = "# dup-ok: inside a string"\n',
        "X = 1\nX = 2  # dup-ok:\n",
        "X = 1  # dup-ok: marker on the first binding does not count\nX = 2\n",
    ],
)
def test_rebinding_fails(tmp_path: Path, source: str) -> None:
    result = run(tmp_path, source)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "bound again" in result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "X = 1\nY = 2\n",
        "X = 1\nX += 1\n",
        "_ = f()\n_ = f()\n",
        "X: int\nX = 1\n",
        "X = X2 = 1\nobj.X = 2\nobj.X = 3\n",
        "def f():\n    a = 1\n    a = 2\n",
        "class C:\n    a = 1\n    a = 2\n",
        "if Y:\n    X = 1\nelif Z:\n    X = 2\nelse:\n    X = 3\n",
        "try:\n    import a\n    X = 1\nexcept ImportError:\n    X = None\n",
        "match Y:\n    case 1:\n        X = 1\n    case _:\n        X = 2\n",
        "X = 1\nX = 2  # dup-ok: override for the local run\n",
        "X = 1\nX = [\n    2,\n]  # dup-ok: compiled in place\n",
    ],
)
def test_single_binding_or_marked_passes(tmp_path: Path, source: str) -> None:
    result = run(tmp_path, source)
    assert result.returncode == 0, result.stdout + result.stderr


def test_baseline_covers_existing_but_not_one_more(tmp_path: Path) -> None:
    assert run(tmp_path, "X = 1\nX = 2\n", "pkg/m.py X 1\n").returncode == 0
    assert run(tmp_path, "X = 1\nX = 2\nX = 3\n", "pkg/m.py X 1\n").returncode == 1
    assert run(tmp_path, "X = 1\nX = 2\n", "pkg/other.py X 1\n").returncode == 1


@pytest.mark.parametrize("args", [("nosuchdir",), ("pkg", "nosuchdir")])
def test_mistyped_path_fails(tmp_path: Path, args: tuple[str, ...]) -> None:
    assert run(tmp_path, "X = 1\n", args=args).returncode == 1


def test_unparsable_file_fails(tmp_path: Path) -> None:
    assert run(tmp_path, "def (:\n").returncode == 1
