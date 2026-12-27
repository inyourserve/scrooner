#!/usr/bin/env python3
"""Fail when a Python file fetches sec.gov without the ONE shared SEC budget.

The budget is 2 requests per second in total for the machine: common/sec_rate.py over common/rate_limiter.py (a
cross-process flock). A private sleep loop is per process, so N processes add up to N times its rate.

An offender is a file that names a sec.gov host, makes an HTTP call (urllib, requests, httpx, http.client, urllib3,
curl/wget) and never calls the budget: sec_rate.wait/limiter/fetch/fetch_to, sec_pace.wait/fetch, SECClient() or
EdgarClient(). A file that builds its own limiter on the SEC lock file is an offender too. Calls are read from the syntax
tree, so a comment or docstring neither offends nor excuses. The check is per file: it does not prove that every call
in a routed file waits first.

The baseline lists the offenders that existed when the check landed: `path count`. Do not add lines.

Usage: check_sec_fetch_limiter.py PATH [PATH ...]   (directories are searched for *.py)
"""

from __future__ import annotations

import ast
import re
import sys
import tokenize
from pathlib import Path

BASELINE = Path(__file__).with_name("sec_fetch_limiter_baseline.txt")

SEC_HOST = re.compile(r"(?:www|data|efts)\.sec\.gov|\bsec\.gov/", re.IGNORECASE)
SEC_LOCK_FILE = "scrooner_sec_rate_limiter.lock"
BUDGET_MODULE = "scrooner_pipeline/common/sec_rate.py"  # the budget itself
SKIP_DIRS = {"node_modules", "__pycache__"}  # hidden directories are skipped too

HTTP_VERBS = ("get", "post", "head", "put", "request", "stream")
HTTP_CALLS = {
    "urllib.request.urlopen",
    "urllib.request.urlretrieve",
    "urllib.request.build_opener",
    "requests.Session",
    "requests.session",
    "httpx.Client",
    "httpx.AsyncClient",
    "http.client.HTTPConnection",
    "http.client.HTTPSConnection",
    "urllib3.PoolManager",
    *(f"{lib}.{verb}" for lib in ("requests", "httpx") for verb in HTTP_VERBS),
}
ROUTED_FUNCTIONS = {
    "sec_rate": {"wait", "limiter", "fetch", "fetch_to"},
    "sec_pace": {"wait", "fetch"},
}
ROUTED_CLASSES = {"SECClient", "EdgarClient"}


def _imports(tree: ast.AST) -> dict[str, str]:
    """Local name -> dotted origin, for every import in the file."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    names[a.asname] = a.name
                else:
                    top = a.name.split(".")[0]
                    names[top] = top
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                names[a.asname or a.name] = f"{node.module or ''}.{a.name}".lstrip(".")
    return names


def _dotted(node: ast.expr, imports: dict[str, str]) -> str:
    """`pace.wait` -> `sec_pace.wait` under `import sec_pace as pace`; "" when the base is not a plain name."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([imports.get(node.id, node.id), *reversed(parts)])


def _is_routed(name: str) -> bool:
    parts = name.split(".")
    if parts[-1] in ROUTED_CLASSES:
        return True
    return len(parts) > 1 and parts[-1] in ROUTED_FUNCTIONS.get(parts[-2], set())


def _shells_out(call: ast.Call, name: str) -> bool:
    """subprocess/os.system running curl or wget."""
    if (
        not (name.startswith("subprocess.") or name in ("os.system", "os.popen"))
        or not call.args
    ):
        return False
    first = call.args[0]
    if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
        first = first.elts[0]
    elif isinstance(first, ast.JoinedStr) and first.values:
        first = first.values[0]
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return False
    words = first.value.split()
    return bool(words) and words[0] in ("curl", "wget")


def offences(source: str) -> list[tuple[int, str]]:
    """(line, what) for every unshared sec.gov request in the file."""
    tree = ast.parse(source)
    imports = _imports(tree)
    http: list[tuple[int, str]] = []
    own_lock: list[tuple[int, str]] = []
    routed = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func, imports)
        routed = routed or _is_routed(name)
        if name in HTTP_CALLS:
            http.append((node.lineno, name))
        elif _shells_out(node, name):
            http.append((node.lineno, "curl/wget subprocess"))
        if name.split(".")[-1] == "CrossProcessRateLimiter":
            values = [*node.args, *(k.value for k in node.keywords)]
            if any(
                isinstance(c, ast.Constant) and SEC_LOCK_FILE in str(c.value)
                for v in values
                for c in ast.walk(v)
            ):
                own_lock.append((node.lineno, "own limiter on the SEC lock file"))
    if routed or not SEC_HOST.search(source):
        http = []
    return sorted(http + own_lock)


def read_baseline(path: Path) -> dict[str, int]:
    entries: dict[str, int] = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            file, count = line.split()
            entries[file] = int(count)
    return entries


def main(argv: list[str], baseline: Path = BASELINE) -> int:
    if not argv:
        print("usage: check_sec_fetch_limiter.py PATH [PATH ...]", file=sys.stderr)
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
            parts = path.relative_to(root).parts
            if any(p.startswith(".") or p in SKIP_DIRS for p in parts):
                continue
            if path.as_posix().endswith(BUDGET_MODULE):
                continue
            checked += 1
            try:
                with tokenize.open(path) as handle:
                    found = offences(handle.read())
            except (SyntaxError, UnicodeDecodeError, tokenize.TokenError) as error:
                print(f"{path}: cannot parse: {error}")
                failures += 1
                continue
            limit = allowed.get(path.as_posix(), 0)
            if len(found) <= limit:
                baselined += len(found)
                continue
            failures += 1
            for line, what in found:
                print(
                    f"{path}:{line}: {what} reaches sec.gov outside the shared limiter ({limit} in the baseline)"
                )
    if failures:
        print(
            "Use sec_rate.wait()/sec_rate.fetch() (pipeline), sec_pace.wait()/sec_pace.fetch() (data-team tools) "
            "or SECClient/EdgarClient."
        )
    print(
        f"checked {checked} files: {failures} failure(s), {baselined} baselined call(s)"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
