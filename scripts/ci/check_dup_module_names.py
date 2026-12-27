#!/usr/bin/env python3
"""Fail when a module binds the same top-level name twice (assignment, def or class).

The later binding silently replaces the earlier one. Ruff F811 covers def/class/import but not assignment:
total_debt.py defined BORROWING_WORD_LB twice and the first pattern was dead code (2026-12-27).

Bindings in exclusive branches (if/else, try body/except, match cases) are alternatives, not duplicates.
`x += ...` and `_` are ignored. A deliberate rebinding needs `# dup-ok: reason` on the first or last line of the
second assignment, or on its def/class/decorator line.

Usage: check_dup_module_names.py PATH [PATH ...]   (directories are searched for *.py)
"""

from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from collections import Counter
from pathlib import Path

DUP_OK = re.compile(r"#\s*dup-ok:\s*\S")

# Rebindings that existed when the check landed: `path name count`. Do not add lines; remove them as files are fixed.
BASELINE = Path(__file__).with_name("dup_module_names_baseline.txt")


def read_baseline(path: Path) -> dict[tuple[str, str], int]:
    entries: dict[tuple[str, str], int] = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            file, name, count = line.split()
            entries[file, name] = int(count)
    return entries


def _names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Starred):
        return _names(target.value)
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for element in target.elts for name in _names(element)]
    return []  # attribute or subscript: not a new module name


def duplicates(source: str) -> list[tuple[str, int, int]]:
    """(name, first line, rebinding line) for every unmarked module-level rebinding."""
    marked = {
        token.start[0]
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and DUP_OK.search(token.string)
    }
    found: list[tuple[str, int, int]] = []

    def bind(name: str, line: int, marker_lines: set[int], seen: dict[str, int]) -> None:
        if name == "_":
            return
        if name in seen and not marker_lines & marked:
            found.append((name, seen[name], line))
        seen[name] = line

    def alternatives(branches: list[list[ast.stmt]], seen: dict[str, int]) -> None:
        merged = dict(seen)
        for branch in branches:
            local = dict(seen)
            walk(branch, local)
            merged.update(local)
        seen.update(merged)

    def walk(body: list[ast.stmt], seen: dict[str, int]) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                lines = {node.lineno, *(d.lineno for d in node.decorator_list)}
                bind(node.name, node.lineno, lines, seen)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                if isinstance(node, ast.AnnAssign) and node.value is None:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                # `a = a = 1` in one statement is one binding
                for name in dict.fromkeys(n for t in targets for n in _names(t)):
                    bind(name, node.lineno, {node.lineno, node.end_lineno or node.lineno}, seen)
            elif isinstance(node, ast.If):
                alternatives([node.body, node.orelse], seen)
            elif isinstance(node, (ast.Try, ast.TryStar)):
                # else runs after the body; each handler replaces it
                alternatives([node.body + node.orelse, *(h.body for h in node.handlers)], seen)
                walk(node.finalbody, seen)
            elif isinstance(node, ast.Match):
                alternatives([case.body for case in node.cases], seen)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                walk(node.body, seen)
                walk(node.orelse, seen)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                walk(node.body, seen)

    walk(ast.parse(source).body, {})
    return found


def main(argv: list[str], baseline: Path = BASELINE) -> int:
    if not argv:
        print("usage: check_dup_module_names.py PATH [PATH ...]", file=sys.stderr)
        return 2
    allowed = read_baseline(baseline)
    failures = checked = baselined = 0
    for root in map(Path, argv):
        # a mistyped path must not pass by checking nothing
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        if not files:
            print(f"{root}: no Python files")
            failures += 1
        for path in files:
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue  # .venv and caches inside a listed directory
            checked += 1
            try:
                with tokenize.open(path) as handle:
                    found = duplicates(handle.read())
            except (SyntaxError, UnicodeDecodeError, tokenize.TokenError) as error:
                print(f"{path}: cannot parse: {error}")
                failures += 1
                continue
            counts = Counter(name for name, _, _ in found)
            for name, count in counts.items():
                limit = allowed.get((path.as_posix(), name), 0)
                if count <= limit:
                    baselined += count
                    continue
                failures += 1
                lines = ", ".join(str(line) for n, _, line in found if n == name)
                first = next(first for n, first, _ in found if n == name)
                print(
                    f"{path}: `{name}` first bound at line {first}, bound again at line(s) {lines}"
                    f" ({count} rebinding(s), {limit} in the baseline); rename, remove, or `# dup-ok: reason`"
                )
    print(f"checked {checked} files: {failures} failure(s), {baselined} baselined rebinding(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
