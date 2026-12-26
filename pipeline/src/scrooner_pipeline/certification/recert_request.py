"""A company whose certificate the weekly re-check withdrew and that passes the mechanical checks again gets a NORMAL
certify request (certified-recheck-weekly.yml, approver-accepted 2026-12-26). Nothing is restored: the withdrawn rows
stay invalidated, and the approver draws on the current coverage (certify_display censuses every changed cell,
recheck.recertification) and records a new verdict.

Conditions: at most one open request per company, citing the withdrawal and its reason; none while the latest registry
row is FAIL (the preparer refiles after the fix); a gate failure files nothing and fails the job.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from psycopg.types.json import Jsonb

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import registry_check
from scrooner_pipeline.common import handoff
from scrooner_pipeline.orchestrator.store import versions_hash

PREPARER = "certified-recheck-weekly"
REQUESTS = "data-team/strategy/approvals/requests"
CERTIFICATION = "data-team/strategy/certification"
RESOLVER = "data-team/tags/line_map/resolver"
CITATION = "- certificate withdrawn: "


@dataclass(frozen=True)
class Outcome:
    ticker: str
    action: (
        str  # requested | already_requested | latest_fail | gate_failed | cannot_file
    )
    detail: str
    request_path: str | None = None

    @property
    def failed(self) -> bool:
        """The company passes, has a withdrawn certificate and nothing is on the way to a new one: the job fails."""
        return self.action in ("gate_failed", "cannot_file")


def run_gate(
    root: Path, export_csv: Path, ticker: str, company_id: int, out: Path
) -> tuple[Path, Path] | str:
    """The top100-flow gate on the current export: (coverage csv, request md), or why it did not pass."""
    resolver = root / RESOLVER
    handoff.ensure(resolver / f"{ticker}.csv")
    code = Path(__file__).resolve().parents[4]
    r = subprocess.run(
        [
            sys.executable,
            "-I",
            str(code / "scripts/ci/top100_gate.py"),
            "--prove-py",
            str(code / "pipeline/src/scrooner_pipeline/proof/prove.py"),
            "--coverage-csv",
            str(export_csv),
            "--company-id",
            str(company_id),
            "--out-dir",
            str(out),
            "--resolver",
            str(resolver),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if r.returncode != 0:
        return (r.stdout + r.stderr).strip()[:600] or f"gate exit {r.returncode}"
    return next(out.glob(f"{ticker}-coverage-*.csv")), next(
        out.glob(f"{ticker}-request-*.md")
    )


_WITHDRAWN = """
select c.id, c.cik, count(*)
from analytics.display_cell_certificate d
join core.company c on c.id = d.company_id
where upper(c.primary_ticker) = %s and d.sample_hash = %s and d.invalidated_reason = %s
group by c.id, c.cik
"""


def _one(conn, sql: str, params: tuple) -> tuple | None:
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(sql, params)
        return cur.fetchone()


def _regression(root: Path, ticker: str, sha: str) -> tuple[Path | None, str]:
    """The latest regression file of the withdrawn certificate and the reason it states."""
    for f in sorted(
        (root / eq.REGRESSIONS).glob(f"{ticker}-????-??-??.md"), reverse=True
    ):
        text = f.read_text(encoding="utf-8")
        if eq.certified_sha(f, text) == sha:
            plan = eq.parse_withdrawal(text)
            return f, plan[1] if plan else "recheck_regression (whole company)"
    return None, "recheck_regression"


def _append(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n{line}\n")


def _free(path: Path, content: bytes) -> Path:
    """path, or path-r2, -r3 ...: a committed coverage or request file is never overwritten with other content."""
    p, n = path, 2
    while p.exists() and p.read_bytes() != content:
        p = path.with_name(f"{path.stem}-r{n}{path.suffix}")
        n += 1
    return p


def _file(
    conn,
    root: Path,
    ticker: str,
    cik: str,
    csv_path: Path,
    md_path: Path,
    citation: str,
    apply: bool,
    judge_version: str,
) -> str:
    """Put the gate's coverage file and request where the approver reads them and file ops.certify_request (with the
    work item its foreign key needs). Returns the request path."""
    data = csv_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    cov = _free(root / CERTIFICATION / csv_path.name, data)
    md = md_path.read_text(encoding="utf-8").replace(
        f"{CERTIFICATION}/{csv_path.name}", f"{CERTIFICATION}/{cov.name}"
    )
    md += f"- preparer: `{PREPARER}`\n{citation}\n"
    req = _free(root / REQUESTS / md_path.name, md.encode())
    rel = f"{REQUESTS}/{req.name}"
    if not apply:
        return rel
    versions = {"recertify_coverage_sha256": sha}
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s, 5, %s, %s, %s, 'done', now()) on conflict (cik, versions_hash) "
            "where status = 'done' and not dry_run do update set updated_at = now() returning id",
            (cik, ["certificate_withdrawn"], Jsonb(versions), versions_hash(versions)),
        )
        item = cur.fetchone()[0]
        cur.execute(
            "insert into ops.certify_request (work_item_id, ticker, coverage_sha256, judge_version, request_path) "
            "values (%s, %s, %s, %s, %s)",
            (item, ticker, sha, judge_version, rel),
        )
    cov.parent.mkdir(parents=True, exist_ok=True)
    req.parent.mkdir(parents=True, exist_ok=True)
    cov.write_bytes(data)
    req.write_text(md, encoding="utf-8")
    conn.commit()
    return rel


def open_requests(
    conn,
    passed: list[str],
    export_csv: Path,
    apply: bool,
    run_id: str,
    root: Path = eq.ROOT,
    judge_version: str | None = None,
    gate: Callable = run_gate,
) -> list[Outcome]:
    """passed: the tickers this run's mechanical checks passed; export_csv: the export they ran on. Companies with no
    withdrawn cell of their registry certificate are left alone. apply=False writes nothing."""
    latest = registry_check.latest_registry(
        registry_check.read_registry(root / eq.REGISTRY)
    )
    history = dc._read_rows(dc.history_path(root / eq.REGISTRY))
    out: list[Outcome] = []
    for t in sorted(set(passed)):
        reg = latest.get(t)
        if reg is None:
            continue
        sha = reg["coverage_sha256"].strip()
        try:
            hit = _one(conn, _WITHDRAWN, (t, sha, registry_check.WITHDRAWN_REASON))
            if hit is None:
                continue
            company_id, cik, cells = hit
            if reg["verdict"].strip().upper() != "PASS":
                out.append(
                    Outcome(
                        t,
                        "latest_fail",
                        f"latest registry row is {reg['verdict']}: the preparer refiles after the fix",
                    )
                )
                continue
            entry, reason = _regression(root, t, sha)
            where = f", see `{entry.relative_to(root).as_posix()}`" if entry else ""
            citation = (
                f"{CITATION}{cells} cell(s) of `{sha[:12]}`, reason `{reason}`{where} "
                f"({run_id}). Nothing is restored: this is a new draw."
            )
            open_row = _one(
                conn,
                "select request_path from ops.certify_request where upper(ticker) = %s and status = 'open' "
                "order by id desc limit 1",
                (t,),
            )
            if open_row:
                rel = open_row[0]
                md = root / rel
                if not md.is_file():
                    out.append(
                        Outcome(
                            t,
                            "cannot_file",
                            "a request is open but its file is missing",
                            rel,
                        )
                    )
                    continue
                if apply and CITATION not in md.read_text(encoding="utf-8"):
                    _append(md, citation)
                out.append(Outcome(t, "already_requested", "one open request", rel))
                continue
            with tempfile.TemporaryDirectory() as tmp:
                gated = gate(root, export_csv, t, company_id, Path(tmp))
                if isinstance(gated, str):
                    out.append(Outcome(t, "gate_failed", gated))
                    continue
                new = dc.sha256(gated[0])
                # the loader keeps one row per (cell, coverage sha): a hash already certified or judged cannot be
                # certified again, and nothing restores the withdrawn rows
                judged = new == sha or any(
                    r["ticker"] == t and r["coverage_sha256"] == new for r in history
                )
                if judged or _one(
                    conn,
                    "select 1 from analytics.display_cell_certificate where company_id = %s and sample_hash = %s "
                    "limit 1",
                    (company_id, new),
                ):
                    out.append(
                        Outcome(
                            t,
                            "cannot_file",
                            f"current coverage {new[:12]} was already judged or certified; it needs the approver",
                        )
                    )
                    continue
                if judge_version is None:
                    raise ValueError("no judge version for the certify request")
                if _one(
                    conn,
                    "select status from ops.certify_request where upper(ticker) = %s and coverage_sha256 = %s",
                    (t, new),
                ):
                    out.append(
                        Outcome(
                            t,
                            "cannot_file",
                            f"coverage {new[:12]} was already requested and is not open",
                        )
                    )
                    continue
                rel = _file(
                    conn, root, t, cik, gated[0], gated[1], citation, apply, judge_version
                )  # fmt: skip
            out.append(Outcome(t, "requested", f"coverage {new[:12]}", rel))
        except (
            Exception
        ) as exc:  # one company's failure is loud, never stops the others
            conn.rollback()
            out.append(Outcome(t, "cannot_file", f"{type(exc).__name__}: {exc}"))
        finally:
            conn.rollback()  # ends the reads; a filed request is committed above
    if apply:
        _record_failures(root, latest, out, run_id)
    return out


def _record_failures(root: Path, latest: dict, out: list[Outcome], run_id: str) -> None:
    """Why a passing company got no request, on the regression file that withdrew it."""
    for o in out:
        if not o.failed:
            continue
        entry, _ = _regression(
            root, o.ticker, latest[o.ticker]["coverage_sha256"].strip()
        )
        if entry is not None:
            why = " ".join(o.detail.split())[:600]
            now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            _append(entry, f"- no certify request: {why} ({now}, {run_id})")
