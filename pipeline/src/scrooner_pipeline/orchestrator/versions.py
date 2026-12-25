"""Current versions a company's served cells are compared against (the catch-up sweep, PIPELINE.md section 3).

Per company: the proof DETECTOR_VERSION, a hash of the loader/writer code (LOADER_SOURCES), a hash of the company's resolver rows (resolver_version ignored, exactly the
diff rule of scripts/ci/top100_changed.py, so a pure version bump re-runs nothing) and a hash of the filings loaded for
it in fsn.filing. Each is read-only and cheap: files plus ONE batched query for the whole cohort.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import re
from pathlib import Path

from scrooner_pipeline.common import handoff

ROOT = Path(__file__).resolve().parents[4]
PROVE = "pipeline/src/scrooner_pipeline/proof/prove.py"
LINE_MAP = "data-team/tags/line_map"
# The code that decides what gets loaded and written: a fix in any of it re-runs every served company (catch-up sweep).
# The orchestrator workflow's push paths and canary diff list the same directories (a test compares them).
PACKAGE = "pipeline/src/scrooner_pipeline"
LOADER_SOURCES = (
    f"{PACKAGE}/fsn_store/**/*.py",
    f"{PACKAGE}/fsn_store/**/*.json",
    f"{PACKAGE}/mapper/**/*.py",
    f"{PACKAGE}/proof/rules.py",
)
# Rules release each company was last resolved under. A refresh rewrites resolver/<T>.csv only when rows differ (the
# resolver_version column ignored), so the file's own stamp cannot say "re-resolved, nothing changed": this ledger does.
RULES_CHECKED = f"{LINE_MAP}/refresh-state/rules_checked.csv"


def rules_number(stamp: str | None) -> int | None:
    """The rules release in a resolver version: 'resolver-all110-.104.d3' or '.104.d3' -> 104 (.dN is a data refresh)."""
    m = re.search(r"(?:^|-)\.(\d+)(?:\.d\d+)?$", (stamp or "").strip())
    return int(m.group(1)) if m else None


def current_rules(root: Path = ROOT) -> int:
    """The newest rules release in line_map/CHANGELOG.md."""
    text = (root / LINE_MAP / "CHANGELOG.md").read_text(encoding="utf-8")
    found = [int(n) for n in re.findall(r"^\|\s*\.(\d+)(?:\.d\d+)?\s*\|", text, re.M)]
    if not found:
        raise RuntimeError("no version row in line_map/CHANGELOG.md")
    return max(found)


def checked_rules(root: Path = ROOT) -> dict[str, int]:
    p = root / RULES_CHECKED
    if not p.is_file():
        return {}
    with p.open(newline="", encoding="utf-8") as fh:
        return {r["ticker"]: int(r["rules"]) for r in csv.DictReader(fh)}


def record_checked(tickers, rules: int, root: Path = ROOT) -> None:
    """The resolver refresh ran these companies under release `rules` (whether or not their rows changed)."""
    have = checked_rules(root)
    have.update({t: rules for t in tickers})
    p = root / RULES_CHECKED
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(("ticker", "rules"))
        w.writerows(sorted(have.items()))


def behind_rules(tickers, root: Path = ROOT) -> set[str]:
    """Tickers with a resolver file whose newest release (file stamp or ledger) is older than the current rules. A file
    with an unreadable stamp counts as behind; a ticker without a file is not listed (that is resolver_missing's)."""
    want, checked, out = current_rules(root), checked_rules(root), set()
    handoff.files(root / LINE_MAP / "resolver")  # fetch missing files together
    for t in tickers:
        p = root / LINE_MAP / "resolver" / f"{t}.csv"
        if checked.get(t, 0) >= want or not p.is_file():
            continue
        with p.open(newline="", encoding="utf-8") as fh:
            first = next(csv.DictReader(fh), None)
        if first is None or (rules_number(first.get("resolver_version")) or 0) < want:
            out.add(t)
    return out


def detector_version(root: Path = ROOT) -> str:
    m = re.search(
        r'^DETECTOR_VERSION\s*=\s*"([^"]+)"', (root / PROVE).read_text(), re.M
    )
    if not m:
        raise RuntimeError("DETECTOR_VERSION not found in proof/prove.py")
    return m.group(1)


def loader_sha(root: Path = ROOT) -> str:
    """Content hash of LOADER_SOURCES. Python files are hashed as their syntax tree, so a comment or formatting change
    re-runs nothing; any other change does."""
    h = hashlib.sha256()
    for pattern in LOADER_SOURCES:
        found = sorted(root.glob(pattern))
        if not found:
            raise RuntimeError(f"loader source {pattern} matches no file")
        for p in found:
            text = p.read_text(encoding="utf-8")
            body = ast.dump(ast.parse(text)) if p.suffix == ".py" else text
            h.update(f"{p.relative_to(root).as_posix()}\0{body}\0".encode())
    return h.hexdigest()[:16]


def resolver_rows_sha(ticker: str, root: Path = ROOT) -> str:
    """sha256 of the company's resolver + rules rows without the resolver_version column ('none' when it has no file)."""
    h, seen = hashlib.sha256(), False
    for rel in (f"{LINE_MAP}/resolver/{ticker}.csv", f"{LINE_MAP}/{ticker}.csv"):
        p = handoff.ensure(root / rel)
        if not p.is_file():
            continue
        seen = True
        rows = []
        for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))):
            rows.append(
                tuple((k, v) for k, v in sorted(r.items()) if k != "resolver_version")
            )
        h.update(rel.encode())
        h.update(repr(sorted(rows)).encode())
    return h.hexdigest()[:16] if seen else "none"


def filings_sha(conn, ciks: list[str]) -> dict[str, str]:
    conn.execute("set statement_timeout = '120s'")
    rows = conn.execute(
        "select cik, array_agg(accession order by accession) from fsn.filing where cik = any(%s) group by cik",
        (ciks,),
    ).fetchall()
    out = {c: "none" for c in ciks}
    for cik, accs in rows:
        out[cik] = hashlib.sha256("|".join(accs).encode()).hexdigest()[:16]
    return out


def current(conn, members, root: Path = ROOT) -> dict[str, dict[str, str]]:
    """cik -> versions dict for every cohort member."""
    det, loader = detector_version(root), loader_sha(root)
    fs = filings_sha(conn, [m.cik for m in members])
    return {
        m.cik: {
            "detector": det,
            "loader": loader,
            "resolver_rows": resolver_rows_sha(m.ticker, root),
            "filings": fs[m.cik],
        }
        for m in members
    }
