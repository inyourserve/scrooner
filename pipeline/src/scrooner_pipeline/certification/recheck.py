"""Weekly certified re-check (SYSTEMS.md #14/#15; workflow certified-recheck-weekly.yml).

Every company whose latest registry.csv verdict is PASS is re-run through certify_display's
mechanical checks (display_cert.certify(..., mechanical=True): gate, hide classes and hide proofs,
badges, total_debt census, derived and combined census; no new draw) on its CURRENT coverage export.
A company that no longer passes, or that is missing from the export, gets a regression entry
data-team/strategy/approvals/regressions/<TICKER>-<date>.md. It never writes a verdict: the
approver (Ritwik) records the next one. A regression also withdraws certificates and opens a CERT_WITHDRAWAL queue
row (withdraw_certificates; the row is exception_queue.regression_rows), per cell or per company (plan_withdrawal;
Dhairya's ruling 2026-12-26, approver conditions A-E):

  A. a CHANGED certified cell (value, badge, display state, accession, period or hide class moved, or its proof went
     stale) withdraws only that cell. A changed cell is a regression even when every mechanical check passes. An
     UNCHANGED cell that now fails a check withdraws the whole company (certified_cell_wrong); so does anything the
     check cannot classify.
     A shown cell the certificate does not cover is listed as uncovered in the regression file (the company then
     counts as partially certified). Certified cells that cannot be read back are an ERROR: the job fails and nothing
     is withdrawn.
  B. more than 10% of the certified shown cells, or more than 199, changed: the whole company (changed_over_limit).
  C. re-certification of a partly withdrawn company: certify_display.py censuses every changed cell
     (recertification) on top of its standard seeded draw and records the previous coverage sha.

Pure apart from the injected fact-source factory, so the same code runs live and in tests.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import registry_check


CHANGED_MAX = 199
CHANGED_MAX_PERCENT = 10
PROOF_STALE = (
    "proof_stale"  # the export's reason code (mapper/top100_coverage.PROOF_STALE)
)


@dataclass(frozen=True)
class Withdrawal:
    scope: str  # "cells" | "company" | "none" (uncovered cells only)
    reason: str  # cells_changed | certified_cell_wrong | changed_over_limit | uncovered_cells
    why: str
    cells: tuple[tuple[str, str, str], ...] = ()  # (data_point, period_end, grain)
    uncovered: tuple[tuple[str, str, str], ...] = ()  # shown now, never certified


def certified_cells(
    certificates: Path, root: Path, ticker: str, sha: str
) -> list[dc.Cell] | None:
    """The cells of the certified coverage file, named by the certificate JSON of this sha. None when they cannot be
    read back exactly (no certificate, no file, another hash): the caller then cannot tell what changed."""
    try:
        doc = json.loads((certificates / f"{ticker}-{sha[:12]}.json").read_text())
        path = root / doc["coverage_path"]
        if doc["coverage_sha256"] != sha or dc.sha256(path) != sha:
            return None
        return dc.read_coverage(path)
    except (OSError, KeyError, ValueError):
        return None


def _moved(old: dc.Cell, new: dc.Cell | None) -> bool:
    """Condition A: did the certified cell change? A cell the filing check now calls wrong (DISAGREE) while it states the
    same number from the same filing is NOT changed: the certificate certified a wrong value."""
    if new is None or new.reason_code == PROOF_STALE:
        return True
    same = (old.value, old.accession, old.period_end) == (
        new.value,
        new.accession,
        new.period_end,
    )
    if old.display == dc.SHOWN and new.proof == "DISAGREE" and same:
        return False
    return (
        not same
        or old.display != new.display
        # a column an older export did not write is not a move
        or (None not in (old.badge, new.badge) and old.badge != new.badge)
        or (
            None not in (old.hide_class, new.hide_class)
            and old.hide_class != new.hide_class
        )
    )


def changed_cells(certified: list[dc.Cell], current: list[dc.Cell]) -> list[dc.Cell]:
    """The certified cells that moved (as certified). A repeated (data_point, fiscal_year) in either file raises: which
    cell is which cannot be told."""
    for cells in (certified, current):
        if len({c.key for c in cells}) != len(cells):
            raise ValueError("a coverage file repeats a (data_point, fiscal_year)")
    now = {c.key: c for c in current}
    return [c for c in certified if _moved(c, now.get(c.key))]


def _failing_keys(run: dc.Run) -> list[tuple[str, str]]:
    """(data_point, fiscal_year) of everything that keeps the mechanical verdict from PASS ('*' is no one cell)."""
    out = [
        (f.data_point, f.fiscal_year)
        for f in run.gate + run.hides
        if f.severity == "FAIL" or (f.severity == "REVIEW" and f.settled is None)
    ]
    for d in (*run.shown, *run.debt, *run.derived):
        if d.result == "MISMATCH" or (d.result != "MATCH" and d.settled is None):
            out.append(d.cell.key)
    return out


def plan_withdrawal(certified: list[dc.Cell], run: dc.Run) -> Withdrawal | None:
    """What to withdraw and what is uncovered for one re-checked company; None when nothing changed, every check passes
    and every shown cell is certified."""
    passed = run.verdict == "PASS"
    before = {c.key for c in certified}
    uncovered = tuple(
        (c.data_point, c.period_end, c.db_grain)
        for c in run.cells
        if c.display == dc.SHOWN and c.key not in before
    )

    def company(reason: str, why: str) -> Withdrawal:
        return Withdrawal("company", reason, why, uncovered=uncovered)

    unknown = "certified_cell_wrong"
    try:
        changed = changed_cells(certified, run.cells)
    except ValueError as exc:
        return company(unknown, f"kind cannot be told: {exc}")
    keys = {c.key for c in changed}
    failing = [] if passed else _failing_keys(run)
    other = sorted(set(failing) - keys)
    if not passed and (other or not failing):
        first = " ".join(other[0]) if other else "no cell named"
        return company(
            unknown,
            f"{len(other)} finding(s) not on a changed certified cell, first: {first}",
        )
    if not changed:
        if not uncovered:
            return None
        return Withdrawal(
            "none",
            "uncovered_cells",
            f"{len(uncovered)} shown cell(s) without a certificate",
            uncovered=uncovered,
        )
    n, shown = len(changed), sum(c.display == dc.SHOWN for c in certified)
    if n > CHANGED_MAX or n * 100 > shown * CHANGED_MAX_PERCENT:
        return company(
            "changed_over_limit",
            f"{n} changed cells of {shown} certified shown cells (limit {CHANGED_MAX_PERCENT}% and {CHANGED_MAX})",
        )
    return Withdrawal(
        "cells",
        "cells_changed",
        f"{n} changed cell(s) of {shown} certified shown cells",
        tuple((c.data_point, c.period_end, c.db_grain) for c in changed),
        uncovered,
    )


def recertification(
    approvals: Path,
    coverage: Path,
    ticker: str,
    root: Path = eq.ROOT,
) -> tuple[str, frozenset[tuple[str, str]]] | None:
    """Condition C: (previous coverage sha, the keys of `coverage` to census) when the company has a regression file and
    no later PASS of another sha replaced that certificate; else None. The census is every withdrawn cell and every cell
    of the new coverage that differs from the certified one. Every regression file of that certificate counts, so a
    withdrawn cell that has since reverted to its certified value is still censused; after any whole-company withdrawal
    (every certified cell is withdrawn) it is every cell of the new coverage."""
    files = sorted((approvals / "regressions").glob(f"{ticker}-????-??-??.md"))
    if not files:
        return None
    f = files[-1]
    sha = eq.certified_sha(f, f.read_text(encoding="utf-8"))
    day = f.stem[len(ticker) + 1 :]
    company_wide, listed = False, set()
    for g in files:
        text = g.read_text(encoding="utf-8")
        if eq.certified_sha(g, text) != sha:
            continue  # an older, replaced certificate
        # None: written before per-cell withdrawal (whole company)
        plan = eq.parse_withdrawal(text)
        if plan is None or plan[0] == "company":
            company_wide = True
        else:
            listed |= set(plan[2])
    history = dc._read_rows(dc.history_path(approvals / "registry.csv"))
    if any(
        r["ticker"] == ticker
        and r["verdict"] == "PASS"
        and r["coverage_sha256"] != sha
        and r["date"] > day
        for r in history
    ):
        return None
    current = dc.read_coverage(coverage)
    if company_wide:
        return sha, frozenset(c.key for c in current)
    certified = certified_cells(approvals / "certificates", root, ticker, sha)
    if certified is None:
        raise ValueError(
            f"{ticker}: partly withdrawn, but the certified coverage {sha[:12]} cannot be read"
        )
    keys = {c.key for c in changed_cells(certified, current)}
    before = {c.key for c in certified}
    keys |= {c.key for c in current if c.key not in before}  # a new cell is changed
    keys |= {
        c.key for c in current if (c.data_point, c.period_end, c.db_grain) in listed
    }
    return sha, frozenset(keys)


@dataclass(frozen=True)
class Result:
    ticker: str
    status: str  # PASS | REGRESSION | ERROR
    detail: str
    entry: Path | None = None  # regression file written
    mechanical_pass: bool = (
        False  # every mechanical check passes, whether or not certified cells moved
    )


# companies that left the universe (written only by orchestrator/retirement.py)
RETIREMENT_LEDGER = "doc/data-moat/team/top1000/retired.csv"


def certified_tickers(registry: Path, ledger: Path) -> list[str]:
    """The tickers to re-check: dc.certified_tickers less the companies retired on or after their latest verdict. A later
    verdict is a new one (a ticker can be reused). The registry keeps the PASS: only the approver writes it."""
    retired = {r["ticker"]: r["retired_on"] for r in dc._read_rows(ledger)}
    dated = {r["ticker"]: r["date"] for r in dc.latest_rows(dc._read_rows(registry))}
    return [
        t
        for t in dc.certified_tickers(registry)
        if t not in retired or dated[t] > retired[t]
    ]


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
    t: str,
    today: str,
    body: str,
    certified_sha: str,
    current_sha: str | None,
    plan: Withdrawal,
) -> str:
    return "\n".join(
        [
            f"# Certified regression: {t}, {today}",
            "",
            "Opened by the weekly certified re-check (certified-recheck-weekly.yml). The company's latest registry.csv "
            "verdict is PASS, but certified cells have moved or its current coverage export no longer passes "
            "certify_display's mechanical checks (no new draw). What is withdrawn is stated below.",
            "",
            f"- certified coverage sha256: `{certified_sha}`",
            f"- current coverage sha256: `{current_sha or 'none (company missing from the export)'}`",
            f"- withdrawal scope: `{plan.scope}`",
            f"- withdrawal reason: `{plan.reason}` ({plan.why})",
            *(f"- withdraw cell: `{'|'.join(c)}`" for c in plan.cells),
            *(f"- uncovered cell: `{'|'.join(c)}`" for c in plan.uncovered),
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
    root: Path = eq.ROOT,
    ledger: Path | None = None,
) -> list[Result]:
    """Re-check every certified ticker. ciks: ticker -> CIK; source_for(ticker) -> fact source. The certificate JSONs
    are beside the registry (certificates/); their coverage_path is relative to root."""
    rows = {r["ticker"]: r for r in dc.latest_rows(dc._read_rows(registry))}
    tickers = certified_tickers(registry, ledger or root / RETIREMENT_LEDGER)
    files = split_export(export_csv, tickers, work_dir)
    out: list[Result] = []
    for t in tickers:
        sha = rows[t].get("coverage_sha256", "")
        try:
            if t not in files:
                body = "**FAIL**: the certified company has no rows in the current coverage export."
                status, cur, detail = "REGRESSION", None, "missing from the export"
                passes = False
                plan = Withdrawal(
                    "company", "certified_cell_wrong", "missing from the export"
                )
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
                certified = certified_cells(
                    registry.parent / "certificates", root, t, sha
                )
                if certified is None:
                    out.append(
                        Result(
                            t,
                            "ERROR",
                            f"certified coverage {sha[:12]} cannot be read (certificate or coverage file missing, or "
                            f"its hash differs): nothing compared, nothing withdrawn; mechanical {run.verdict}",
                        )
                    )
                    continue
                found = plan_withdrawal(certified, run)
                if found is None:
                    out.append(
                        Result(
                            t, "PASS", "mechanical checks pass", mechanical_pass=True
                        )
                    )
                    continue
                plan = found
                passes = run.verdict == "PASS"
                status = "REGRESSION"
                detail = f"mechanical {run.verdict}; withdraw {plan.scope}: {plan.why}"
                body = dc.render(run, today, "weekly certified re-check")
                if causes := open_causes(run):
                    body = f"{body}\n\n{causes}"
        except Exception as exc:  # a broken source or bad input is loud, never a pass
            out.append(Result(t, "ERROR", f"{type(exc).__name__}: {exc}"))
            continue
        regressions_dir.mkdir(parents=True, exist_ok=True)
        p = regressions_dir / f"{t}-{today}.md"
        p.write_text(_entry(t, today, body, sha, cur, plan))
        out.append(Result(t, status, detail, p, passes))
    return out


_VALID_CELLS = """
from analytics.display_cell_certificate d, core.company c
where c.id = d.company_id and upper(c.primary_ticker) = %s and d.sample_hash = %s and d.invalidated_at is null
"""


def invalidate_cells(cur, reason: str, selection: str, params: tuple) -> int:
    """THE certificate withdrawal write: stamp the cells `selection` (a from/where over alias d) picks."""
    cur.execute(
        "update analytics.display_cell_certificate x set invalidated_at = now(), invalidated_reason = %s "
        f"where x.id in (select d.id {selection})",
        (reason, *params),
    )
    return cur.rowcount


def withdraw_certificates(
    conn, tickers: list[str], apply: bool, root: Path = eq.ROOT
) -> dict[str, int]:
    """Withdraw the certificate cells of each regressed ticker (invalidated_at / invalidated_reason, the columns every
    certification reader already honours) and open its CERT_WITHDRAWAL queue row, in one transaction. A regression
    file of scope `cells` withdraws only the cells it lists; any other withdraws every valid cell of the certified sha.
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
            text = (root / rows[t].source_path).read_text(encoding="utf-8")
            plan = eq.parse_withdrawal(text)
            if plan is not None and plan[0] == "none":
                out[t] = 0  # uncovered cells only: the queue row, no withdrawal
                continue
            only = ""
            params: tuple = key
            if plan is not None and plan[0] == "cells":
                only = (
                    " and (d.data_point, d.period_end, d.grain) in "
                    "(select * from unnest(%s::text[], %s::date[], %s::text[]))"
                )
                params = (*key, *(list(col) for col in zip(*plan[2], strict=True)))
            if apply:
                out[t] = invalidate_cells(
                    cur,
                    registry_check.WITHDRAWN_REASON,
                    f"{_VALID_CELLS}{only}",
                    params,
                )
            else:
                cur.execute(f"select count(*) {_VALID_CELLS}{only}", params)
                out[t] = cur.fetchone()[0]
    # commits (apply) or rolls back (dry run) the whole transaction, the updates above included
    eq.load(conn, [rows[t] for t in sorted(out)], apply)
    return out


def exit_code(results: list[Result]) -> int:
    """0 every certified company passes; 1 a regression; 2 an error (a re-check that could not run)."""
    if any(r.status == "ERROR" for r in results):
        return 2
    return 1 if any(r.status == "REGRESSION" for r in results) else 0
