"""The way back for a certificate the weekly re-check withdrew (certified-recheck-weekly.yml, last steps).

The autoload never reloads a withdrawn (ticker, sha) and the loader inserts ON CONFLICT DO NOTHING, so without this a
withdrawn certificate could never return. Only companies that pass the mechanical re-check in the SAME run are looked at:

  same coverage   the current export, rebuilt in the shape of the certified file, hashes to the certified sha256: the
                  withdrawal came from a since-fixed checker or serving fault. The withdrawn rows are made valid again,
                  in one transaction that then runs analytics.invalidate_display_cell_certificates; if any restored cell
                  no longer matches the live display (value, accession, restatement, a newer certificate) all of it rolls
                  back. The CERT_WITHDRAWAL queue row closes with rule cert.reinstate@1.
  other coverage  it is a new certificate: nothing is restored. The top100-flow gate (scripts/ci/top100_gate.py) writes a
                  normal certification request, filed in ops.certify_request for the approver (new draw, new verdict);
                  the queue row stays open and points at it. The approver is never the preparer (PREPARER).

Every action is recorded as a dated line, with the run id, in the regression file that caused the withdrawal; a
reinstated file no longer stands (exception_queue.regression_rows). Dry run (apply=False) writes nothing at all.
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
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
RULE_REINSTATE = "cert.reinstate@1"
RULE_RECERTIFIED = "cert.recertified@1"
TEST_PATH = "pipeline/tests/unit/test_cert_reinstate.py"
QUARTERS_CSV = "top100-coverage-quarters.csv"
CERTIFICATES = "data-team/strategy/approvals/certificates"
REQUESTS = "data-team/strategy/approvals/requests"
CERTIFICATION = "data-team/strategy/certification"
RESOLVER = "data-team/tags/line_map/resolver"


@dataclass(frozen=True)
class Outcome:
    ticker: str
    action: str  # reinstated | resolved | requested | already_requested | refused | no_request
    detail: str
    cells: int = 0
    request_path: str | None = None

    @property
    def failed(self) -> bool:
        """The company is passing but has no certificate and nothing is on the way to one: the job fails on it."""
        return self.action in ("refused", "no_request")


class _Refused(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def certified_shape(
    export_csv: Path, company_id: int, certified_file: Path, out: Path
) -> str | None:
    """sha256 of the company's current rows written the way the certified file was (scripts/ci/top100_gate.py: annual
    rows, then quarter rows with their extra columns when the certified file has them). None: no rows today. A column
    added or removed since certification changes the hash, which sends the company to a new draw."""
    with certified_file.open(newline="", encoding="utf-8") as fh:
        with_quarters = "grain" in (csv.DictReader(fh).fieldnames or [])
    fields: list[str] = []
    rows: list[dict] = []
    paths = [export_csv]
    quarters = export_csv.with_name(QUARTERS_CSV)
    if with_quarters and quarters.is_file():
        paths.append(quarters)
    for p in paths:
        with p.open(newline="", encoding="utf-8") as fh:
            rd = csv.DictReader(fh)
            mine = [r for r in rd if r.get("company_id") == str(company_id)]
            if p == export_csv and not mine:
                return None
            if mine:
                fields += [c for c in (rd.fieldnames or []) if c not in fields]
                rows += mine
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    return dc.sha256(out)


def certified_file(root: Path, ticker: str, sha: str) -> Path:
    """The coverage file the certificate was judged on, checked against its hash."""
    cert = root / CERTIFICATES / f"{ticker}-{sha[:12]}.json"
    path = root / json.loads(cert.read_text(encoding="utf-8"))["coverage_path"]
    if dc.sha256(path) != sha:
        raise ValueError(f"{path}: does not hash to the certified {sha[:12]}")
    return path


def note(regression_file: Path, label: str, text: str) -> None:
    with regression_file.open("a", encoding="utf-8") as fh:
        fh.write(f"\n- {label}: {text}\n")


# ------------------------------------------------------------------ database
_CELLS = """
select c.id, c.primary_ticker, c.cik,
       count(d.id) filter (where d.invalidated_reason = %(reason)s and d.sample_hash = %(sha)s),
       count(d.id) filter (where d.invalidated_at is null and d.sample_hash = %(sha)s),
       count(d.id) filter (where d.invalidated_at is null and d.sample_hash <> %(sha)s)
from analytics.display_cell_certificate d
join core.company c on c.id = d.company_id
where upper(c.primary_ticker) = %(ticker)s
group by c.id, c.primary_ticker, c.cik
"""
_CLOSE = """
update ops.exception_queue set closed_at = now(), closed_by = %s, close_rule_id = %s, close_test_path = %s, detail = %s
where idempotency_key = %s and closed_at is null
"""


def _key(ticker: str, sha: str) -> str:
    return f"CERT_WITHDRAWAL|{ticker}|RECHECK_REGRESSION|{sha}"


def state(conn, ticker: str, sha: str) -> tuple[int, str, int, int, int] | None:
    """(company_id, cik, withdrawn cells, valid cells on sha, valid cells on another sha); None without certificate rows."""
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(
            _CELLS,
            {"reason": registry_check.WITHDRAWN_REASON, "sha": sha, "ticker": ticker},
        )
        rows = cur.fetchall()
    conn.rollback()
    if not rows:
        return None
    if len(rows) > 1:
        raise ValueError(f"{ticker}: certificate rows under {len(rows)} companies")
    cid, _, cik, withdrawn, valid, other = rows[0]
    return cid, cik, withdrawn, valid, other


def restore(
    conn, ticker: str, company_id: int, sha: str, apply: bool, by: str, detail: str
) -> int:
    """Make the withdrawn rows of (company, sha) valid again and close the queue row, or nothing (_Refused). The dry run
    does the same writes and rolls them back, so it refuses exactly what the apply would."""
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 120000")
        cur.execute(
            "update analytics.display_cell_certificate set invalidated_at = null, invalidated_reason = null "
            "where company_id = %s and sample_hash = %s and invalidated_reason = %s",
            (company_id, sha, registry_check.WITHDRAWN_REASON),
        )
        restored = cur.rowcount
        cur.execute(
            "select analytics.invalidate_display_cell_certificates(%s)", (company_id,)
        )
        stamped = cur.fetchone()[0]
        if stamped:
            cur.execute(
                "select invalidated_reason, count(*) from analytics.display_cell_certificate "
                "where company_id = %s and sample_hash = %s and invalidated_at = now() group by 1 order by 1",
                (company_id, sha),
            )
            why = ", ".join(f"{r} x{n}" for r, n in cur.fetchall())
            conn.rollback()
            raise _Refused(
                f"{stamped} restored cell(s) no longer match the live display ({why}); certificate stays withdrawn"
            )
        cur.execute(_CLOSE, (by, RULE_REINSTATE, TEST_PATH, detail, _key(ticker, sha)))
    conn.commit() if apply else conn.rollback()
    return restored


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


def _free(path: Path, content: bytes) -> Path:
    """path, or path-r2, -r3 ...: a committed coverage or request file is never overwritten with other content."""
    p, n = path, 2
    while p.exists() and p.read_bytes() != content:
        p = path.with_name(f"{path.stem}-r{n}{path.suffix}")
        n += 1
    return p


def requested_already(root: Path, sha: str) -> str | None:
    for f in sorted((root / REQUESTS).glob("*-request-*.md")):
        if f"sha256: `{sha}`" in f.read_text(encoding="utf-8"):
            return f"{REQUESTS}/{f.name}"
    return None


def file_request(
    conn,
    root: Path,
    ticker: str,
    cik: str,
    csv_path: Path,
    md_path: Path,
    apply: bool,
    run_id: str,
    judge_version: str,
    queue_key: str,
) -> str:
    """Put the gate's coverage file and request where the approver reads them, file ops.certify_request (with the work
    item its foreign key needs) and point the queue row at it. Returns the request path."""
    data = csv_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    cov = _free(root / CERTIFICATION / csv_path.name, data)
    md = md_path.read_text(encoding="utf-8").replace(
        f"{CERTIFICATION}/{csv_path.name}", f"{CERTIFICATION}/{cov.name}"
    )
    md += (
        f"- preparer: `{PREPARER}`\n"
        f"- re-certification after a withdrawn certificate: {run_id}\n"
    )
    req = _free(root / REQUESTS / md_path.name, md.encode())
    rel = f"{REQUESTS}/{req.name}"
    if not apply:
        return rel
    versions = {"recertify_coverage_sha256": sha}
    vh = versions_hash(versions)
    detail = (
        f"certificate withdrawn; the company passes again on other coverage {sha[:12]}: "
        f"new certification requested ({rel}), {run_id}"
    )
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s, 5, %s, %s, %s, 'done', now()) on conflict (cik, versions_hash) "
            "where status = 'done' and not dry_run do update set updated_at = now() returning id",
            (cik, ["certificate_withdrawn"], Jsonb(versions), vh),
        )
        item = cur.fetchone()[0]
        cur.execute(
            "insert into ops.certify_request (work_item_id, ticker, coverage_sha256, judge_version, request_path) "
            "values (%s, %s, %s, %s, %s) on conflict (ticker, coverage_sha256, judge_version) "
            "do update set request_path = excluded.request_path",
            (item, ticker, sha, judge_version, rel),
        )
        cur.execute(
            "update ops.exception_queue set detail = %s, evidence_locator = %s, last_seen_at = now() "
            "where idempotency_key = %s and closed_at is null",
            (detail, rel, queue_key),
        )
    cov.parent.mkdir(parents=True, exist_ok=True)
    req.parent.mkdir(parents=True, exist_ok=True)
    cov.write_bytes(data)
    req.write_text(md, encoding="utf-8")
    conn.commit()
    return rel


def record_blocked(conn, entry: Path, key: str, why: str, run_id: str) -> None:
    """A passing company that gets neither its certificate back nor a request: say why on the entry and the queue row."""
    why = " ".join(why.split())[:600]
    note(entry, "not reinstated", f"{why} ({_now()}, {run_id})")
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(
            "update ops.exception_queue set detail = %s, last_seen_at = now() "
            "where idempotency_key = %s and closed_at is null",
            (f"certificate withdrawn; not reinstated: {why}, {run_id}", key),
        )
    conn.commit()


def close_recertified(conn, root: Path, run_id: str) -> list[str]:
    """A withdrawn sha replaced by a newer PASS certificate that is valid in the database: its queue row is done."""
    latest = registry_check.latest_registry(
        registry_check.read_registry(root / eq.REGISTRY)
    )
    db = registry_check.read_db(conn)
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(
            "select idempotency_key, ticker, source_sha from ops.exception_queue "
            "where closed_at is null and root_cause_family = 'cert_withdrawal:RECHECK_REGRESSION'"
        )
        closed = []
        for key, t, old in cur.fetchall():
            reg = latest.get(t)
            if not reg or reg["verdict"].strip().upper() != "PASS":
                continue
            new = reg["coverage_sha256"].strip()
            if new == old or db.get(t) != [new]:
                continue
            cur.execute(
                _CLOSE,
                (
                    run_id,
                    RULE_RECERTIFIED,
                    TEST_PATH,
                    f"replaced by certificate {new[:12]} ({reg['date']})",
                    key,
                ),
            )
            closed.append(t)
    conn.commit()
    return closed


# ------------------------------------------------------------------ the run
def reinstate(
    conn,
    passed: list[str],
    export_csv: Path,
    apply: bool,
    run_id: str,
    root: Path = eq.ROOT,
    judge_version: str | None = None,
    gate: Callable = run_gate,
) -> list[Outcome]:
    """passed: the tickers this run's mechanical re-check passed; export_csv: the export it checked."""
    latest = registry_check.latest_registry(
        registry_check.read_registry(root / eq.REGISTRY)
    )
    standing = {r.ticker: r for r in eq.regression_rows(root)}
    out: list[Outcome] = []
    for t in sorted(set(passed)):
        reg = latest.get(t)
        if not reg or reg["verdict"].strip().upper() != "PASS":
            continue
        sha = reg["coverage_sha256"].strip()
        entry = None
        done = len(out)
        try:
            st = state(conn, t, sha)
            if st is None:
                continue
            cid, cik, withdrawn, valid, other = st
            if t in standing:
                entry = root / standing[t].source_path
            # healthy: a valid certificate and no regression standing. Another valid sha: registry_check's business.
            if other or (not withdrawn and (entry is None or not valid)):
                continue
            with tempfile.TemporaryDirectory() as tmp:
                now_sha = certified_shape(
                    export_csv, cid, certified_file(root, t, sha), Path(tmp) / "c.csv"
                )
                if now_sha == sha:
                    why = (
                        f"rule {RULE_REINSTATE}: coverage {sha[:12]} is byte-identical to the certified file and the "
                        f"mechanical checks pass, {run_id}"
                    )
                    if withdrawn:
                        n = restore(conn, t, cid, sha, apply, run_id, why)
                        action = "reinstated"
                    else:  # never withdrawn (a dry-run withdrawal, or a record lost): only the records are open
                        n, action = 0, "resolved"
                        if apply:
                            with conn.cursor() as cur:
                                cur.execute("set local statement_timeout = 60000")
                                cur.execute(
                                    _CLOSE,
                                    (
                                        run_id,
                                        RULE_REINSTATE,
                                        TEST_PATH,
                                        why,
                                        _key(t, sha),
                                    ),
                                )
                            conn.commit()
                    if apply and entry is not None:
                        note(entry, "reinstated", f"{_now()}: {n} cell(s), {why}")
                    out.append(Outcome(t, action, why, n))
                    continue
                if not withdrawn:
                    continue
                gated = gate(root, export_csv, t, cid, Path(tmp) / "gate")
                if isinstance(gated, str):
                    out.append(
                        Outcome(
                            t,
                            "no_request",
                            f"coverage changed and the gate fails: {gated}",
                        )
                    )
                    continue
                new_sha = dc.sha256(gated[0])
                if have := requested_already(root, new_sha):
                    out.append(
                        Outcome(
                            t, "already_requested", f"coverage {new_sha[:12]}", 0, have
                        )
                    )
                    continue
                if judge_version is None:
                    raise ValueError("no judge version for the certify request")
                rel = file_request(
                    conn, root, t, cik, gated[0], gated[1], apply, run_id,
                    judge_version, _key(t, sha),
                )  # fmt: skip
                if apply and entry is not None:
                    note(
                        entry,
                        "new certify request",
                        f"`{rel}` (coverage sha256 {new_sha}), {_now()}, {run_id}",
                    )
                out.append(
                    Outcome(
                        t,
                        "requested",
                        f"coverage {new_sha[:12]} != certified {sha[:12]}",
                        0,
                        rel,
                    )
                )
        except _Refused as exc:
            out.append(Outcome(t, "refused", str(exc)))
        except (
            Exception
        ) as exc:  # one company's failure is loud and never stops the others
            conn.rollback()
            out.append(Outcome(t, "refused", f"{type(exc).__name__}: {exc}"))
        finally:
            if apply and entry is not None and len(out) > done and out[-1].failed:
                record_blocked(conn, entry, _key(t, sha), out[-1].detail, run_id)
    if apply:
        for t in close_recertified(conn, root, run_id):
            out.append(Outcome(t, "resolved", f"rule {RULE_RECERTIFIED}"))
    return out


def copy_records(root: Path, dest: Path) -> int:
    """The changed regression, request and certification files, copied under dest with their repo paths."""
    r = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--",
         eq.REGRESSIONS, REQUESTS, CERTIFICATION],
        cwd=root, capture_output=True, text=True, check=True,
    )  # fmt: skip
    n = 0
    for line in r.stdout.splitlines():
        rel = line[3:]
        if (root / rel).is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, dest / rel)
            n += 1
    return n
