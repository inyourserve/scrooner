"""Weekly certified re-check (SYSTEMS.md #14/#15; workflow certified-recheck-weekly.yml).

Every company whose latest registry.csv verdict is PASS is re-run through certify_display's
mechanical checks (display_cert.certify(..., mechanical=True): gate, hide classes and hide proofs,
badges, total_debt census, derived and combined census; no new draw) on its CURRENT coverage export.
A company that no longer passes, or that is missing from the export, gets a regression entry
data-team/strategy/approvals/regressions/<TICKER>-<date>.md. It never writes a verdict: the
approver (Ritwik) records the next one. A regression also withdraws that company's certificate and opens a
CERT_WITHDRAWAL queue row (withdraw_certificates; the row is exception_queue.regression_rows). The way back is
certification/reinstate.py, run by the same workflow.

Pure apart from the injected fact-source factory, so the same code runs live and in tests.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import registry_check


@dataclass(frozen=True)
class Result:
    ticker: str
    status: str  # PASS | REGRESSION | ERROR
    detail: str
    entry: Path | None = None  # regression file written


def company_ids(summary_csv: Path, tickers: list[str]) -> dict[str, int]:
    """ticker -> core.company id from the committed coverage summary. A certified ticker not in it
    is an error (it cannot be re-checked), never a silent skip."""
    with open(summary_csv, newline="") as fh:
        ids = {r["ticker"]: int(r["company_id"]) for r in csv.DictReader(fh)}
    missing = [t for t in tickers if t not in ids]
    if missing:
        raise ValueError(f"certified tickers not in {summary_csv}: {missing}")
    return {t: ids[t] for t in tickers}


def split_export(
    export_csv: Path, tickers: list[str], out_dir: Path
) -> dict[str, Path]:
    """One per-company coverage file per certified ticker found in the export (same header)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(export_csv, newline="") as fh:
        rd = csv.DictReader(fh)
        fields = rd.fieldnames or []
        rows: dict[str, list[dict]] = {t: [] for t in tickers}
        for r in rd:
            if r.get("ticker") in rows:
                rows[r["ticker"]].append(r)
    paths = {}
    for t, rs in rows.items():
        if not rs:
            continue
        p = out_dir / f"{t}-current-coverage.csv"
        with open(p, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            w.writerows(rs)
        paths[t] = p
    return paths


def company_finding_reads(
    reads_dir: Path | None, ticker: str, current_sha: str
) -> dict[tuple[str, str, str], dck.Read]:
    """Every settled finding read of one company (reads/<T>-<sha12>[-suffix].csv, audit sheets excluded).

    A content-keyed read (cell_value/cell_accession/cell_period/cell_tag columns) is loaded from any of the company's
    files, whatever coverage sha it was written against: apply_finding_reads settles a finding with it only while the
    current cell has that content, so a new coverage export does not re-open a settled finding every week. A legacy
    read (no fingerprint) is keyed by its file's sha and loads only from the file of the CURRENT coverage sha. Two
    reads of one finding that disagree resolve to MISMATCH (a wrong value is never hidden by an older MATCH)."""
    out: dict[tuple[str, str, str], dck.Read] = {}
    if reads_dir is None or not reads_dir.is_dir():
        return out
    for f in sorted(reads_dir.glob(f"{ticker}-*.csv")):
        if f.stem.endswith("-audit"):
            continue
        current = f.stem[len(ticker) + 1 :].startswith(current_sha[:12])
        for k, r in dck.load_finding_reads(f).items():
            if not r.cell and not current:
                continue
            old = out.get(k)
            if old is None or (r.verdict == "MISMATCH" and old.verdict == "MATCH"):
                out[k] = r
    return out


def open_causes(run: dc.Run) -> str:
    """The cause of every OPEN cell of the export, by data point and reason code, as a markdown section ('' when none).
    The gate finding says only 'OPEN cell'; LRCX 2026-12-21 (8 OPEN weighted_basic_shares) took a code-history dive to
    explain, and a rule bump's proof_stale cells would read as 12 unexplained failures per company."""
    groups: dict[tuple[str, str], list[str]] = {}
    for c in run.cells:
        if c.display == dc.OPEN:
            groups.setdefault(
                (c.data_point, c.reason_code or "no reason_code"), []
            ).append(c.fiscal_year)
    if not groups:
        return ""
    lines = ["## OPEN cells by cause", ""]
    for (dp, why), fys in sorted(groups.items()):
        lines.append(f"- {dp}: {why}, {len(fys)} cell(s), FY{', FY'.join(sorted(fys))}")
    return "\n".join(lines)


def _entry(
    t: str, today: str, body: str, certified_sha: str, current_sha: str | None
) -> str:
    return "\n".join(
        [
            f"# Certified regression: {t}, {today}",
            "",
            "Opened by the weekly certified re-check (certified-recheck-weekly.yml). The company's latest registry.csv "
            "verdict is PASS, but its current coverage export no longer passes certify_display's mechanical checks "
            "(no new draw). The certificate is in doubt until the approver re-certifies or rules on the findings below.",
            "",
            f"- certified coverage sha256: `{certified_sha}`",
            f"- current coverage sha256: `{current_sha or 'none (company missing from the export)'}`",
            "",
            body,
            "",
        ]
    )


def recheck(
    registry: Path,
    export_csv: Path,
    ciks: dict[str, str],
    source_for: Callable[[str], dc.FactSource],
    work_dir: Path,
    regressions_dir: Path,
    today: str,
    reads_dir: Path | None = None,
) -> list[Result]:
    """Re-check every certified ticker. ciks: ticker -> CIK; source_for(ticker) -> fact source."""
    rows = {r["ticker"]: r for r in dc.latest_rows(dc._read_rows(registry))}
    tickers = dc.certified_tickers(registry)
    files = split_export(export_csv, tickers, work_dir)
    out: list[Result] = []
    for t in tickers:
        sha = rows[t].get("coverage_sha256", "")
        try:
            if t not in files:
                body = "**FAIL**: the certified company has no rows in the current coverage export."
                status, cur, detail = "REGRESSION", None, "missing from the export"
            else:
                cur_sha = dc.sha256(files[t])
                run = dc.certify(
                    t,
                    ciks[t],
                    files[t],
                    source_for(t),
                    mechanical=True,
                    finding_reads=company_finding_reads(reads_dir, t, cur_sha),
                    strict_reads=False,
                )
                cur = run.coverage_sha256
                if run.verdict == "PASS":
                    out.append(Result(t, "PASS", "mechanical checks pass"))
                    continue
                status, detail = "REGRESSION", f"mechanical {run.verdict}"
                body = dc.render(run, today, "weekly certified re-check")
                if causes := open_causes(run):
                    body = f"{body}\n\n{causes}"
        except Exception as exc:  # a broken source or bad input is loud, never a pass
            out.append(Result(t, "ERROR", f"{type(exc).__name__}: {exc}"))
            continue
        regressions_dir.mkdir(parents=True, exist_ok=True)
        p = regressions_dir / f"{t}-{today}.md"
        p.write_text(_entry(t, today, body, sha, cur))
        out.append(Result(t, status, detail, p))
    return out


_VALID_CELLS = """
from analytics.display_cell_certificate d, core.company c
where c.id = d.company_id and upper(c.primary_ticker) = %s and d.sample_hash = %s and d.invalidated_at is null
"""


# a sha withdrawn, reinstated and failing again: the loader's upsert never reopens a closed company-level row
_REOPEN = """
update ops.exception_queue set closed_at = null, closed_by = null, close_rule_id = null, close_test_path = null,
       close_hide_class = null, close_evidence = null, opened_at = now(), reopened_count = reopened_count + 1
where idempotency_key = any(%s) and closed_at is not null
"""


def withdraw_certificates(
    conn,
    tickers: list[str],
    apply: bool,
    root: Path = eq.ROOT,
    run_id: str = "manual",
) -> dict[str, int]:
    """Withdraw the certificate of each regressed ticker (invalidated_at / invalidated_reason on its valid cells, the
    columns every certification reader already honours) and open its CERT_WITHDRAWAL queue row, in one transaction.
    Returns ticker -> cells withdrawn (dry run: that would be). A ticker with no standing regression file raises."""
    rows = {r.ticker: r for r in eq.regression_rows(root)}
    missing = sorted(set(tickers) - set(rows))
    if missing:
        raise ValueError(f"no standing regression entry for {missing}")
    out = {}
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        for t in sorted(set(tickers)):
            key = (t, rows[t].source_sha)
            if apply:
                cur.execute(
                    "update analytics.display_cell_certificate x set invalidated_at = now(), invalidated_reason = %s "
                    f"where x.id in (select d.id {_VALID_CELLS})",
                    (registry_check.WITHDRAWN_REASON, *key),
                )
                out[t] = cur.rowcount
            else:
                cur.execute(f"select count(*) {_VALID_CELLS}", key)
                out[t] = cur.fetchone()[0]
        if apply:
            cur.execute(_REOPEN, ([rows[t].idempotency_key for t in out],))
    # commits (apply) or rolls back (dry run) the whole transaction, the updates above included
    eq.load(conn, [rows[t] for t in sorted(out)], apply)
    if apply:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for t, n in out.items():
            with (root / rows[t].source_path).open("a", encoding="utf-8") as fh:
                fh.write(
                    f"\n- withdrawn: {now}: {n} certified cell(s), mechanical re-check failed, {run_id}\n"
                )
    return out


def exit_code(results: list[Result]) -> int:
    """0 every certified company passes; 1 a regression; 2 an error (a re-check that could not run)."""
    if any(r.status == "ERROR" for r in results):
        return 2
    return 1 if any(r.status == "REGRESSION" for r in results) else 0
