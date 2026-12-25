"""Keep ops.certify_request.status in step with the approver's recorded verdicts (migration 0138).

CLI: python -m scrooner_pipeline.orchestrator.certify_status [--registry PATH] [--repo PATH] [--dry-run]   (DATABASE_URL)

Rules (the approver records verdicts; this only mirrors them, it never decides one):
  - a row whose (ticker, coverage_sha256) is in registry.csv takes that verdict: PASS -> verdict_pass, FAIL -> verdict_fail,
    verdict_at = the registry date, verdict_commit = newest commit that wrote that registry row (short sha, if git can tell);
  - else a row with a NEWER request (higher id) for the same ticker and a different coverage sha -> superseded;
  - else open.
A verdict_fail also writes the judge's failing reasons into its work item's stage 5 detail (key "judge"), read from the
committed certificate (approvals/certificates/<TICKER>-<sha12>.json), so a FAIL is actionable from the queue; a later
PASS on that coverage removes them.
Idempotent; only rows whose status/commit/date would change are written.

Where it runs: certificate-autoload.yml, on every push that changes registry.csv (full history, fetch-depth 0), so a
recorded verdict closes its request within minutes; and the orchestrator's report job. 2026-12-21: PFE, ALOV, CRAC, MMTX
and the 22 shells stayed 'open' because only the orchestrator report ran this, and no orchestrator run finished after
their registry rows; that report's checkout is shallow, where `git log -G` sees the one grafted commit "add" every row,
so every verdict_commit read the newest main sha (fa0ec252 for ETS/LKSP, whose rows came in b742be713). In a shallow
clone the commit is now unknown: an unchanged verdict keeps its stored commit, a new one stores none until a
full-history run fills it in.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from psycopg.types.json import Jsonb

REGISTRY = "data-team/strategy/approvals/registry.csv"
VERDICT_STATUS = {"PASS": "verdict_pass", "FAIL": "verdict_fail"}


def read_registry(path: Path) -> dict[tuple[str, str], tuple[str, datetime]]:
    """(ticker, coverage_sha256) -> (status, verdict date). Later registry rows win."""
    out: dict[tuple[str, str], tuple[str, datetime]] = {}
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            v = (r.get("verdict") or "").strip().upper()
            if v not in VERDICT_STATUS:
                continue
            at = datetime.strptime(r["date"].strip(), "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
            out[(r["ticker"].strip().upper(), r["coverage_sha256"].strip().lower())] = (
                VERDICT_STATUS[v],
                at,
            )
    return out


MAX_REASONS = 20
MAX_REASON_CHARS = 300


def _reason(data_point: str, fiscal_year: str, text: str) -> str:
    return f"{data_point} {fiscal_year}: {text}"[:MAX_REASON_CHARS]


def fail_reasons(registry_path: Path, ticker: str, sha: str) -> dict:
    """Why the judge failed this coverage file: the certificate's wrong reads, FAIL gate findings and MISMATCH cells (its
    unsettled REVIEW / NOT_FOUND items only when it has none of those), or the registry's numbers when the draw bound
    alone failed it or no certificate JSON was committed. One entry per cell; `total` counts them all."""
    with registry_path.open(newline="") as f:
        row = [
            r
            for r in csv.DictReader(f)
            if r["ticker"].strip().upper() == ticker
            and r["coverage_sha256"].strip().lower() == sha
        ][-1]
    numbers = (
        f"{row.get('errors') or '?'} error(s) in {row.get('n') or '?'} drawn cells, "
        f"95% upper bound {row.get('upper_bound_95') or '?'}"
    )
    cert = registry_path.parent / "certificates" / f"{ticker}-{sha[:12]}.json"
    if not cert.is_file():
        return {
            "verdict": "FAIL",
            "reasons": [f"no certificate JSON committed; {numbers}"],
            "total": 1,
            "source": registry_path.name,
        }
    doc = json.loads(cert.read_text(encoding="utf-8"))
    if doc["coverage_sha256"] != sha:
        raise ValueError(f"{cert.name}: certificate is of another coverage file")
    wrong: dict[tuple[str, str], str] = {}
    open_items: dict[tuple[str, str], str] = {}
    for r in (doc.get("draw_check") or {}).get("read_cells") or ():
        if r["verdict"] == "MISMATCH":
            key = (r["data_point"], str(r["fiscal_year"]))
            wrong.setdefault(key, _reason(*key, f"filing read: {r['evidence']}"))
    for g in doc.get("gate") or ():
        key = (g["data_point"], str(g["fiscal_year"]))
        if g["severity"] == "FAIL":
            wrong.setdefault(key, _reason(*key, g["detail"]))
        elif g["severity"] == "REVIEW" and not g.get("read_settled"):
            open_items.setdefault(key, _reason(*key, f"REVIEW {g['detail']}"))
    for c in doc.get("cells") or ():
        key = (c["data_point"], str(c["fiscal_year"]))
        if c["result"] == "MISMATCH":
            wrong.setdefault(key, _reason(*key, c["detail"]))
        elif c["result"] not in ("MATCH", "SAMPLED"):
            open_items.setdefault(key, _reason(*key, f"{c['result']} {c['detail']}"))
    found = list((wrong or open_items).values()) or [numbers]
    return {
        "verdict": "FAIL",
        "reasons": found[:MAX_REASONS],
        "total": len(found),
        "source": f"certificates/{cert.name}",
    }


def record_judge(conn, work_item_id: int, sha: str, judge: dict | None) -> None:
    """Set (FAIL) or remove (PASS) the judge's reasons on the work item's stage 5 detail, unless that stage has since
    been run for another coverage file."""
    same_file = "work_item_id = %s and stage = 5 and coalesce(detail->>'coverage_sha256', %s) = %s"
    if judge is None:
        conn.execute(
            f"update ops.work_item_stage set detail = detail - 'judge' where {same_file} and detail ? 'judge'",
            (work_item_id, sha, sha),
        )
        return
    conn.execute(
        f"update ops.work_item_stage set detail = detail || %s where {same_file} "
        "and detail->'judge' is distinct from %s",
        (Jsonb({"judge": judge}), work_item_id, sha, sha, Jsonb(judge)),
    )


def is_shallow(repo: Path) -> bool:
    """True for a shallow clone, and when git cannot answer (a commit read there would be a guess)."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            check=False,
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return r.returncode != 0 or r.stdout.strip() != "false"


def registry_commit(
    repo: Path, registry: str, ticker: str, verdict: str, sha: str
) -> str | None:
    """Short sha of the NEWEST commit that wrote this exact registry row (ticker, verdict, sha): a verdict that was
    corrected (PASS then FAIL on the same coverage) reports the commit of the final one. None when git cannot tell,
    and None in a shallow clone (its grafted root commit appears to add every row)."""
    if is_shallow(repo):
        return None
    try:
        r = subprocess.run(
            [
                "git",
                "log",
                "--format=%h",
                "-G",
                f"^{ticker},[^,]*,{verdict},{sha}",
                "--",
                registry,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = r.stdout.split() if r.returncode == 0 else []
    return lines[0][:9] if lines else None


def sync(
    conn, registry_path: Path, repo: Path | None = None, dry_run: bool = False
) -> dict[str, int]:
    """Set status on every ops.certify_request row; returns the status counts after the sync."""
    reg = read_registry(registry_path)
    rows = conn.execute(
        "select id, ticker, coverage_sha256, status, verdict_commit, verdict_at, work_item_id "
        "from ops.certify_request order by id"
    ).fetchall()
    newest: dict[tuple[str, str], int] = {}  # ticker -> id of the newest request
    for rid, tk, *_ in rows:
        newest[tk.upper()] = max(newest.get(tk.upper(), 0), rid)
    commit_cache: dict[tuple[str, str], str | None] = {}
    final: dict[str, int] = {}
    for rid, tk, sha, status, vcommit, vat, work_item_id in rows:
        key = (tk.upper(), sha.lower())
        if key in reg:
            new, at = reg[key]
            if repo is not None and key not in commit_cache:
                commit_cache[key] = registry_commit(
                    repo, REGISTRY, key[0], new.removeprefix("verdict_").upper(), key[1]
                )
            # unknown commit (shallow clone, no git): keep the stored one only for the same verdict
            commit = commit_cache.get(key) or (vcommit if new == status else None)
        elif rid < newest[tk.upper()]:
            new, at, commit = "superseded", None, None
        else:
            new, at, commit = "open", None, None
        final[new] = final.get(new, 0) + 1
        if not dry_run and new in VERDICT_STATUS.values():
            record_judge(
                conn,
                work_item_id,
                sha,
                fail_reasons(registry_path, *key) if new == "verdict_fail" else None,
            )
        if (new, commit, at) != (status, vcommit, vat) and not dry_run:
            conn.execute(
                "update ops.certify_request set status = %s, verdict_commit = %s, verdict_at = %s where id = %s",
                (new, commit, at, rid),
            )
    return final


def main(argv=None) -> int:
    import os

    import psycopg

    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[4]))
    ap.add_argument("--registry")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    repo = Path(a.repo)
    url = os.environ.get("SCROONER_DATABASE_URL") or os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True, connect_timeout=30) as c:
        c.execute("set statement_timeout = 120000")
        print(
            "certify_request status:",
            sync(
                c, Path(a.registry) if a.registry else repo / REGISTRY, repo, a.dry_run
            ),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
