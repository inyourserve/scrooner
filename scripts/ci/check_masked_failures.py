#!/usr/bin/env python3
"""Fail when a workflow `run:` step or a shell script under scripts/ can hide a program's failure.

Three patterns (audit 2026-12-25: a crashed queue sync, resolver and certify all reported green):
  pipe      `program ... | head` in a shell without pipefail: the step takes the last command's status.
  swallow   `program ... || true|echo|tail|head|printf|:`: the failure is replaced by a success.
  continue  `continue-on-error: true` on a step or job.

A deliberate tolerance stays only with its reason: `# tolerated: <why>` on the same line or in the comment lines
directly above (above the `run:` step for a whole-line reason is not enough: keep it next to the code).

usage: python3 scripts/ci/check_masked_failures.py [repo root]   (exit 1 and one line per finding)
"""

import re
import sys
from pathlib import Path

PROGRAM = re.compile(
    r"(?<![\w./-])(?:uv|uvx|python3?|psql|pg_dump|pg_restore|gh|git|curl|zcat|npm|node|scrooner(?:-[a-z]+)?|\$PY|\$\{PY\})(?![\w-])"
    r"|/bin/python\b"
)
SWALLOW = re.compile(r"\|\|\s*\{?\s*(?:true\b|:(?![\w=])|echo\b|printf\b|tail\b|head\b)")
# `|| { ...; }` that still fails or records the failure is handling, not swallowing
HANDLED = re.compile(r"\b(?:exit|return)\s+(?:[1-9]|\$|\"\")|\b(?:continue|break)\b|[A-Za-z_\]]=")
TOLERATED = re.compile(r"#\s*tolerated:\s*\S")


def _blank_strings(line: str) -> str:
    """Drop quoted text and comments, so `|` inside a string is not a pipe. `"$(cmd)"` keeps its command."""
    line = re.sub(r"'[^']*'", "''", line)
    line = re.sub(r'"(?:[^"\\$`]|\\.|\$(?!\())*"', '""', line)
    return re.sub(r"(^|\s)#.*$", r"\1", line)


def _commands(lines: list[str]):
    """(first line index, joined logical line): backslash, trailing `|`/`||`/`&&` and leading `|` continue a command."""
    buf, start = "", 0
    for i, raw in enumerate(lines):
        line = raw.strip()
        if line.startswith("#") and not buf:
            continue
        if not buf:
            start = i
        buf += " " + line.removesuffix("\\")
        following = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if line.endswith(("\\", "|", "&&")) or following.startswith("|"):
            continue
        yield start, i, buf.strip()
        buf = ""
    if buf:
        yield start, len(lines) - 1, buf.strip()


def _tolerated(lines: list[str], start: int, end: int) -> bool:
    if any(TOLERATED.search(x) for x in lines[start : end + 1]):
        return True
    i = start - 1
    while i >= 0 and lines[i].strip().startswith("#"):
        if TOLERATED.search(lines[i]):
            return True
        i -= 1
    return False


def scan_shell(lines: list[str], pipefail: bool):
    """(line index, kind, command) for every hidden failure in one shell body."""
    pipefail = pipefail or any(re.match(r"\s*(set\s[^#]*pipefail|setopt\s[^#]*pipefail)", x) for x in lines)
    for start, end, command in _commands(lines):
        bare = _blank_strings(command)
        kinds = []
        if not pipefail:
            for m in re.finditer(r"(?<!\|)\|(?![|&])", bare):
                # the command feeding this pipe: from the last `;`, `&&`, `||`, `$(` or `{` before it
                feeder = re.split(r";|&&|\|\||\$\(|\{(?=\s)", bare[: m.start()])[-1]
                if PROGRAM.search(feeder):
                    kinds.append("pipe")
                    break
        for m in SWALLOW.finditer(bare):
            feeder = re.split(r";|&&|\$\(|\{(?=\s)", bare[: m.start()])[-1]
            group = bare[m.start() :].lstrip("| ")
            handled = group.startswith("{") and HANDLED.search(group.split("}", 1)[0] if "${" not in group else group)
            if PROGRAM.search(feeder) and not handled:
                kinds.append("swallow")
                break
        if kinds and not _tolerated(lines, start, end):
            for kind in kinds:
                yield start, kind, command


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _block(lines: list[str], i: int) -> list[int]:
    """Indexes of the lines nested under line i (deeper indent; blank lines inside belong to it)."""
    out = []
    for j in range(i + 1, len(lines)):
        if lines[j].strip() and _indent(lines[j]) <= _indent(lines[i]):
            break
        out.append(j)
    return out


def scan_workflow(text: str):
    """(line number, kind, command) for one workflow file (no YAML parser in the locked dependencies)."""
    lines = text.splitlines()
    bash_default = [False, False]  # [workflow, current job] `defaults: run: shell: bash` (= bash -eo pipefail)
    i = 0
    while i < len(lines):
        line, ind = lines[i], _indent(lines[i])
        stripped = line.strip()
        if ind == 2 and stripped.endswith(":") and not stripped.startswith("#"):
            bash_default[1] = False
        if stripped == "defaults:" and ind in (0, 4):
            bash_default[ind // 4] = any(lines[j].strip().startswith("shell: bash") for j in _block(lines, i))
        if re.match(r"(- )?continue-on-error:\s*true\b", stripped) and not _tolerated(lines, i, i):
            yield i + 1, "continue", stripped
        m = re.match(r"\s*(?:- )?run:\s*(.*)$", line)
        if m:
            key = line.index("run:")
            # the step's own lines, to find its `shell:`
            first = i
            while first > 0 and not (lines[first].lstrip().startswith("- ") and _indent(lines[first]) < key):
                first -= 1
            step = [first, *_block(lines, first)]
            shell = next((lines[j].split("shell:", 1)[1].strip() for j in step
                          if re.match(rf"(?:\s{{{key}}}|\s{{{key - 2}}}- )shell:", lines[j])), "")
            pipefail = shell.startswith("bash") if shell else any(bash_default)
            inline = m.group(1).split(" #", 1)[0].strip()
            if inline in ("|", ">", "|-", ">-", "|+", ">+"):
                body_idx = []
                for j in range(i + 1, len(lines)):
                    if lines[j].strip() and _indent(lines[j]) <= key:
                        break
                    body_idx.append(j)
                body = [lines[j] for j in body_idx]
                if inline.startswith(">"):
                    body = [" ".join(x.strip() for x in body)]
                for k, kind, command in scan_shell(body, pipefail):
                    yield i + 2 + k, kind, command
                i += len(body_idx)
            else:
                above = i
                while above > 0 and lines[above - 1].strip().startswith("#"):
                    above -= 1
                for _, kind, command in scan_shell([*lines[above:i], m.group(1)], pipefail):
                    yield i + 1, kind, command
        i += 1


def scan_repo(root: Path) -> list[str]:
    found = []
    for path in sorted((root / ".github" / "workflows").glob("*.yml")):
        for line, kind, command in scan_workflow(path.read_text(encoding="utf-8")):
            found.append(f"{path.relative_to(root)}:{line}: {kind}: {command[:160]}")
    for path in sorted((root / "scripts").rglob("*.sh")):
        for k, kind, command in scan_shell(path.read_text(encoding="utf-8").splitlines(), False):
            found.append(f"{path.relative_to(root)}:{k + 1}: {kind}: {command[:160]}")
    return found


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
    found = scan_repo(root)
    for f in found:
        print(f"::error::{f}")
    print(f"{len(found)} hidden-failure site(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
