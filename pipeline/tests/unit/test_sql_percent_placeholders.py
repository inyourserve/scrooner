"""psycopg reads every `%` in a query that has parameters as a placeholder, comments included.

The nightly refresh failed four nights running (2026-11-12..15, runs 43297498847..43749760986) with
`ProgrammingError: incomplete placeholder: '%'` because a SQL comment in reprocess_recent_filers.sh said
"about 73% already had". This scans the triple-quoted SQL of the Python heredocs in pipeline/scripts/*.sh."""

import ast
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
HEREDOC = re.compile(r"<<'?PY'?\n(.*?)\nPY\n", re.S)
TRIPLE = re.compile(r'"""(.*?)"""', re.S)
# allowed: %s, %b, %t, %(name)s, %% ; anything else is a stray percent. Valid tokens are consumed left to right,
# so the second % of a %% is not read as the start of another one.
VALID = re.compile(r"%%|%[sbt]|%\([A-Za-z_][A-Za-z0-9_]*\)[sbt]")


def stray(line: str) -> bool:
    return "%" in VALID.sub("", line)


def stray_percents(text: str) -> list[str]:
    out = []
    for py in HEREDOC.findall(text):
        for sql in TRIPLE.findall(py):
            if "%s" not in sql and "%(" not in sql:
                continue  # no parameters: psycopg leaves % alone
            for line in sql.splitlines():
                if stray(line):
                    out.append(line.strip())
    return out


def test_a_doubled_percent_is_not_stray():
    assert not stray("like 'calc:%%' and x = %s and y = %(y)s") and stray("like 'calc:%%%'")


def test_detector_catches_a_percent_in_a_sql_comment():
    bad = "x=$(python3 - <<'PY'\ncur.execute(\n    \"\"\"\n    select 1 where a = %s\n    -- about 73% done\n    \"\"\", (1,))\nPY\n)\n"
    assert stray_percents(bad) == ["-- about 73% done"]


def test_no_stray_percent_in_parameterised_sql_of_pipeline_scripts():
    found = {
        p.name: hits for p in sorted(SCRIPTS.glob("*.sh")) if (hits := stray_percents(p.read_text()))
    }
    assert found == {}


SRC = Path(__file__).resolve().parents[2] / "src" / "scrooner_pipeline"


def stray_in_module(source: str) -> list[str]:
    """`.execute(SQL, params)` / `.executemany(...)` where SQL is a literal or a module-level constant: the Python
    the reprocess script and the nightly stages call (2026-12-27: the .sh scan alone did not cover it)."""
    tree = ast.parse(source)
    constants = {
        t.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        for t in node.targets
        if isinstance(t, ast.Name)
    }
    out = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        if call.func.attr not in ("execute", "executemany") or len(call.args) < 2:
            continue
        arg = call.args[0]
        sql = constants.get(arg.id) if isinstance(arg, ast.Name) else getattr(arg, "value", None)
        if isinstance(sql, str):
            out += [line.strip() for line in sql.splitlines() if stray(line)]
    return out


def test_module_detector_catches_a_percent_in_a_constant():
    bad = 'Q = """\n-- about 73% done\nselect %s\n"""\ncur.execute(Q, (1,))\ncur.execute("select 5 % 2")\n'
    assert stray_in_module(bad) == ["-- about 73% done"]


def test_no_stray_percent_in_parameterised_sql_of_the_package():
    found = {
        str(p.relative_to(SRC)): hits
        for p in sorted(SRC.rglob("*.py"))
        if (hits := stray_in_module(p.read_text()))
    }
    assert found == {}
