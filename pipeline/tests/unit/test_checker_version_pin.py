"""fsn_store/checks_version.py numbers say which checkout's check rows are newer. They only can if they go up with every
change: a changed checker or register fails here until its number is raised and the pin set."""

import ast
import hashlib
import json
from pathlib import Path

from scrooner_pipeline.common import filer_xbrl_errors as fxe
from scrooner_pipeline.common import fsn_dropped_facts as fdf
from scrooner_pipeline.fsn_store import checks, checks_version

CHECKER_PIN = (1, "bbb876b7cddf513babaa9bb45ec40426047b3a941cb2c652bf8bcf849fc7a88d")
REGISTER_PIN = (1, "d2ffa72ecfa82aa919f0c59feb6a07684dd5448b38204d3f7cef447a61cb42b7")


def checker_hash() -> str:
    """The syntax tree of the checker's sources: a comment or formatting edit does not count."""
    root = Path(checks.__file__).resolve().parents[1]
    h = hashlib.sha256()
    for rel in checks.CHECKER_SOURCES:
        h.update(ast.dump(ast.parse((root / rel).read_text())).encode())
    return h.hexdigest()


def register_hash() -> str:
    rows = [
        sorted(
            json.dumps(c.as_detail(), sort_keys=True, default=str)
            for c in fxe.all_corrections()
        ),
        sorted(
            json.dumps(f.as_detail(), sort_keys=True, default=str)
            for f in fdf.load().values()
        ),
    ]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def test_a_checker_change_raises_checker_version():
    assert (checks_version.CHECKER_VERSION, checker_hash()) == CHECKER_PIN, (
        "the checker changed: raise CHECKER_VERSION in fsn_store/checks_version.py (never reuse or lower it), then set "
        f"CHECKER_PIN = ({checks_version.CHECKER_VERSION}, {checker_hash()!r}) with the raised number"
    )


def test_a_register_change_raises_register_version():
    assert (checks_version.REGISTER_VERSION, register_hash()) == REGISTER_PIN, (
        "a correction register changed: raise REGISTER_VERSION in fsn_store/checks_version.py, then set "
        f"REGISTER_PIN = ({checks_version.REGISTER_VERSION}, {register_hash()!r}) with the raised number"
    )
