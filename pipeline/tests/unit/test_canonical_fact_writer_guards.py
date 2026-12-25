"""No canonical_fact writer can be added without a guard (common/blocked_writes.py).

Static, two steps. A definition WRITES when its SQL text inserts into, updates or deletes from canonical_fact; a
definition that refers to a writing one writes too, however many calls away. @fail_on_blocked_writes stops that chain.
Every CLI command, `main` and script body that the chain still reaches must be in NOT_WRITERS with the reason."""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[2]
REPO = PIPELINE.parent
ROOTS = [
    PIPELINE / "src",
    PIPELINE / "scripts",
    REPO / "scripts",
    REPO / "data-team",
    REPO / "apps",
]
SKIP_DIRS = {"tests", "node_modules", ".venv", "__pycache__", ".next"}
GUARD = "fail_on_blocked_writes"

WRITE_SQL = re.compile(
    r"(insert\s+into|delete\s+from|update|merge\s+into|copy)\s+(only\s+)?"
    r"(\{\w+\}\.|analytics\.)?canonical_fact(?![_a-z0-9])",
    re.I,
)

# reached by the scan but cannot change canonical_fact: entry -> why
_SQL_FILE = "writes the SQL into a file for the release manager; its own connection only selects"
_ROLLED_BACK = "resolves inside a transaction it always rolls back"
NOT_WRITERS: dict[str, str] = {
    "pipeline.scripts.authority_gate_dry_run:<module>": _ROLLED_BACK,
    "scrooner_pipeline.jobs.normalize:tagmap_authority_cmd": _ROLLED_BACK
    + " (--apply writes core.fact only)",
    "pipeline.scripts.split_rebase_dryrun:<module>": "read-only session",
    "pipeline.scripts.split_rebase_dryrun:main": "read-only session",
    **{
        f"pipeline.scripts.slot_records.{name}": _SQL_FILE
        for name in (
            "bs_before_image:<module>",
            "capex_release_package:<module>",
            "cash_release_package:<module>",
            "cf_release_package:<module>",
            "da_release_package:<module>",
            "fills_release_package:<module>",
            "is_package:<module>",
            "is_package:main",
            "is_reason_package:<module>",
            "is_reason_package:main",
        )
    },
}


def _files() -> list[Path]:
    return sorted(
        p
        for root in ROOTS
        if root.is_dir()
        for p in root.rglob("*.py")
        if not SKIP_DIRS & set(p.relative_to(REPO).parts)
        and not p.name.startswith("test_")
    )


def _module(path: Path) -> str:
    if path.is_relative_to(PIPELINE / "src"):
        parts = path.relative_to(PIPELINE / "src").with_suffix("").parts
    else:
        parts = path.relative_to(REPO).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _text(node: ast.AST) -> str:
    """The string constants under a node, an f-string's placeholders kept as {name}."""
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) else "{" + ast.unparse(v.value) + "}"
            for v in node.values
        )
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ""
    return "\n".join(_text(c) for c in ast.iter_child_nodes(node))


def _decorators(node: ast.AST) -> list[str]:
    return [ast.unparse(d) for d in getattr(node, "decorator_list", [])]


def analyze(sources: dict[str, str]) -> tuple[set[str], set[str]]:
    """module -> source text. Returns (modules holding write SQL, entry points that reach it unguarded)."""
    trees = {m: ast.parse(s) for m, s in sources.items()}
    defs: dict[tuple[str, str], list[ast.stmt]] = {}
    for mod, tree in trees.items():
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [stmt.name]
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                targets = getattr(stmt, "targets", None) or [stmt.target]
                names = [t.id for t in targets if isinstance(t, ast.Name)]
            else:
                names = []
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            for name in names or ["<module>"]:
                defs.setdefault((mod, name), []).append(stmt)

    aliases: dict[str, dict[str, str]] = {}  # module -> local name -> dotted target
    for mod, tree in trees.items():
        table = aliases[mod] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    table[a.asname or a.name] = f"{node.module}.{a.name}"
            elif isinstance(node, ast.Import):
                for a in node.names:
                    table[a.asname or a.name] = a.name

    @functools.cache
    def target(dotted: str) -> tuple[str, str] | None:
        mod, _, name = dotted.rpartition(".")
        if (mod, name) in defs:
            return mod, name
        # a script importing its neighbour by bare name
        found = [k for k in defs if k[1] == name and k[0].endswith(f".{mod}")]
        return found[0] if mod and len(found) == 1 else None

    def refs(mod: str, node: ast.AST) -> set[tuple[str, str]]:
        out = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Name):
                key = (mod, n.id) if (mod, n.id) in defs else None
                if key is None and n.id in aliases[mod]:
                    key = target(aliases[mod][n.id])
            elif isinstance(n, ast.Attribute):
                head, _, rest = ast.unparse(n).partition(".")
                if head not in aliases[mod]:
                    continue
                key = target(f"{aliases[mod][head]}.{rest}")
            else:
                continue
            if key:
                out.add(key)
        return out

    edges = {k: set().union(*(refs(k[0], s) for s in v)) for k, v in defs.items()}
    direct = {k for k, v in defs.items() if any(WRITE_SQL.search(_text(s)) for s in v)}
    guarded = {k for k, v in defs.items() if any(GUARD in _decorators(s) for s in v)}
    exposed = direct - guarded
    while True:
        more = {k for k, to in edges.items() if to & exposed} - guarded - exposed
        if not more:
            break
        exposed |= more

    entries = set()
    for mod, name in exposed:
        decorators = [d for s in defs[mod, name] for d in _decorators(s)]
        if name in ("main", "<module>") or any(".command(" in d for d in decorators):
            entries.add(f"{mod}:{name}")
    # @app.command registers what is below it: a guard above it is not the registered function
    for k in guarded:
        for s in defs[k]:
            names = _decorators(s)
            command = [i for i, d in enumerate(names) if ".command(" in d]
            if command and names.index(GUARD) < command[0]:
                entries.add(f"{k[0]}:{k[1]}")
    return {m for m, _ in direct}, entries


def _repo() -> tuple[set[str], set[str]]:
    return analyze({_module(p): p.read_text() for p in _files()})


def test_every_entry_point_that_reaches_canonical_fact_is_guarded():
    _, entries = _repo()
    assert not sorted(entries - set(NOT_WRITERS)), (
        "guard with @fail_on_blocked_writes and skip or refuse owned companies"
    )
    assert not sorted(set(NOT_WRITERS) - entries), "stale NOT_WRITERS entry"


def test_the_scan_finds_a_new_writer_and_its_callers():
    lib = 'SQL = f"delete from {schema}.canonical_fact"\ndef write(conn):\n    conn.execute(SQL)\n'
    cli = (
        "from pkg import lib\n"
        "def helper(conn):\n    lib.write(conn)\n"
        '@app.command("go")\ndef go_cmd():\n    helper(None)\n'
    )
    assert analyze({"pkg.lib": lib, "pkg.cli": cli}) == (
        {"pkg.lib"},
        {"pkg.cli:go_cmd"},
    )
    below = cli.replace("def go_cmd", "@fail_on_blocked_writes\ndef go_cmd")
    assert analyze({"pkg.lib": lib, "pkg.cli": below})[1] == set()
    above = cli.replace(
        '@app.command("go")', '@fail_on_blocked_writes\n@app.command("go")'
    )
    assert analyze({"pkg.lib": lib, "pkg.cli": above})[1] == {"pkg.cli:go_cmd"}
    for verb in (
        "insert into analytics.canonical_fact (a)",
        "UPDATE analytics.canonical_fact cf",
    ):
        assert analyze({"m": f'def main():\n    run("{verb}")\n'})[1] == {"m:main"}
    assert (
        analyze(
            {
                "m": 'def main():\n    run("delete from analytics.canonical_fact_retired")\n'
            }
        )[1]
        == set()
    )
