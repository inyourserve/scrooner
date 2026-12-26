"""Weekly certified re-check: certify_display's mechanical checks (no new draw) on every certified
company's current coverage export (logic: scrooner_pipeline/certification/recheck.py).

  # the company ids to export (latest registry verdict PASS), comma separated; empty when none
  python pipeline/scripts/recheck_certified.py --list-ids

  # re-check against a fresh export (read-only fsn.* queries over DATABASE_URL)
  python pipeline/scripts/recheck_certified.py --coverage OUT/top100-coverage.csv --live

  # withdraw the certificates of that run's regressions and queue them (dry run without --apply)
  python pipeline/scripts/recheck_certified.py --withdraw-from results.json [--apply]

  # the way back: restore withdrawn certificates of companies that passed on identical coverage, request a new
  # certification for those that passed on other coverage (dry run without --apply)
  python pipeline/scripts/recheck_certified.py --reinstate-from passed.json --coverage OUT/top100-coverage.csv [--apply]

Writes data-team/strategy/approvals/regressions/<TICKER>-<date>.md for each certified company that no
longer passes. Exit 0 all pass, 1 a regression, 2 an error (a re-check that could not run).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import recheck as rc

REPO = Path(__file__).resolve().parents[2]
APPROVALS = REPO / "data-team/strategy/approvals"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--registry", type=Path, default=APPROVALS / "registry.csv")
    ap.add_argument(
        "--summary",
        type=Path,
        default=REPO / "data-team/strategy/top100-coverage-summary.csv",
    )
    ap.add_argument("--list-ids", action="store_true")
    ap.add_argument("--coverage", type=Path, help="current coverage export (per-cell)")
    ap.add_argument("--live", action="store_true", help="read fsn.* over DATABASE_URL")
    ap.add_argument("--reads-dir", type=Path, default=APPROVALS / "reads")
    ap.add_argument("--out-dir", type=Path, default=APPROVALS / "regressions")
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument(
        "--results-out", type=Path, help="write the regressed tickers (JSON list)"
    )
    ap.add_argument(
        "--withdraw-from",
        type=Path,
        help="a --results-out file: withdraw those certificates and queue them",
    )
    ap.add_argument(
        "--passed-out", type=Path, help="write the passing tickers (JSON list)"
    )
    ap.add_argument(
        "--reinstate-from",
        type=Path,
        help="a --passed-out file (needs --coverage): reinstate or re-request withdrawn certificates",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="with --withdraw-from / --reinstate-from: write (production write); without it, dry run",
    )
    a = ap.parse_args(argv)
    if a.withdraw_from:
        return withdraw(json.loads(a.withdraw_from.read_text()), a.apply)
    if a.reinstate_from:
        if not a.coverage:
            ap.error("--reinstate-from needs --coverage")
        return reinstate(json.loads(a.reinstate_from.read_text()), a.coverage, a.apply)
    if not a.registry.exists():
        print(f"::error::no registry at {a.registry}")
        return 2
    tickers = dc.certified_tickers(a.registry)
    ids = rc.company_ids(a.summary, tickers)
    if a.list_ids:
        print(",".join(str(ids[t]) for t in tickers))
        return 0
    if not (a.coverage and a.live):
        ap.error("give --list-ids, or --coverage and --live")
    if not tickers:
        print(
            "no certified company (no latest PASS in the registry): nothing to re-check"
        )
        return 0
    from scrooner_pipeline.db.connection import get_connection

    with get_connection() as conn, tempfile.TemporaryDirectory() as tmp:
        ciks = {t: dc.resolve_cik(conn, ids[t]) for t in tickers}
        src = dc.SqlFactSource(conn)
        results = rc.recheck(
            a.registry,
            a.coverage,
            ciks,
            lambda _t: src,
            Path(tmp),
            a.out_dir,
            a.date,
            a.reads_dir,
        )
    for r in results:
        line = f"{r.ticker} {r.status}: {r.detail}" + (
            f" -> {r.entry}" if r.entry else ""
        )
        print(("::error::" if r.status != "PASS" else "") + line)
    if a.results_out:
        a.results_out.write_text(
            json.dumps([r.ticker for r in results if r.status == "REGRESSION"])
        )
    if a.passed_out:
        a.passed_out.write_text(
            json.dumps([r.ticker for r in results if r.status == "PASS"])
        )
    print(
        f"certified re-check: {sum(r.status == 'PASS' for r in results)}/{len(results)} pass"
    )
    return rc.exit_code(results)


def run_id() -> str:
    """Who acts, for the records: the workflow run, or the local user."""
    if rid := os.environ.get("GITHUB_RUN_ID"):
        return f"certified-recheck-weekly run {rid}"
    return f"manual run by {os.environ.get('USER', 'unknown')}"


def reinstate(passed: list[str], export: Path, apply: bool) -> int:
    from scrooner_pipeline.certification import reinstate as ri
    from scrooner_pipeline.db.connection import get_connection
    from scrooner_pipeline.proof.prove import DETECTOR_VERSION

    with get_connection() as conn:
        outcomes = ri.reinstate(
            conn,
            passed,
            export,
            apply,
            run_id(),
            judge_version=f"{DETECTOR_VERSION}+gate@1",
        )
    dry = "" if apply else " (dry run, nothing written)"
    for o in outcomes:
        where = f" -> {o.request_path}" if o.request_path else ""
        n = f", {o.cells} cell(s)" if o.cells else ""
        line = f"{o.ticker} {o.action}{n}: {o.detail}{where}{dry}"
        print(("::error::" if o.failed else "") + line)
    if not outcomes:
        print("no withdrawn certificate among the passing companies")
    return 1 if any(o.failed for o in outcomes) else 0


def withdraw(tickers: list[str], apply: bool) -> int:
    if not tickers:
        print("no regressed company: nothing to withdraw")
        return 0
    from scrooner_pipeline.db.connection import get_connection

    with get_connection() as conn:
        cells = rc.withdraw_certificates(conn, tickers, apply, run_id=run_id())
    verb = "withdrawn" if apply else "would be withdrawn (dry run)"
    for t, n in cells.items():
        print(f"{t}: {n} certified cell(s) {verb}, CERT_WITHDRAWAL queue row")
    return 0


if __name__ == "__main__":
    sys.exit(main())
