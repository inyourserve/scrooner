#!/usr/bin/env python3
"""Per-company certification gate for the top100-flow workflow (founder rule 2026-11-16, doc 02 / 438677db;
method: data-team/strategy/approvals/CERTIFICATION-METHOD-2026-11-16.md).

Reads the coverage export of the flow run, keeps ONE company's rows and decides PASS / FAIL / SKIP.
It does not recompute display rules: the `display` column (SHOWN_VALUE / HIDDEN_ROW / HIDDEN_YEAR / OPEN) is
written by scrooner_pipeline.mapper.top100_coverage. Until that column exists the gate returns SKIP and writes
nothing to send.

PASS needs all of:
  0. at least one SHOWN_VALUE row (gate_ready needs shown cells);
  1. zero rows with display == OPEN;
  2. every SHOWN_VALUE row has an accession and an R page, and every part in `parts`
     ("Tag=value@accession#Rpage;...") carries both;
  3. no SHOWN_VALUE row has reason_code no_public_filing_for_period or before_first_10k (a shown cell must be a
     value; those reasons are the evidence of a hidden year, so they are allowed only on HIDDEN_* rows).
On PASS it writes <out>/<TICKER>-coverage-<date>.csv and <out>/<TICKER>-request-<date>.md (hash, counts by display
class, proof DETECTOR_VERSION, resolver file + resolver_version, run URL). Exit codes: 0 PASS, 1 FAIL, 3 SKIP (no display column), 2 usage/input error.
"""

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pipeline" / "src"))

from scrooner_pipeline.common import handoff  # noqa: E402

BAD_REASONS = {"no_public_filing_for_period", "before_first_10k"}
ACC = re.compile(r"^\d{10}-\d{2}-\d{6}$")
PART = re.compile(r"@(\d{10}-\d{2}-\d{6})#(R\d+(?:\.htm)?)$")
# a quarter derived by subtraction states its two year-to-date inputs by filing, with no R page
QUARTER_PART = re.compile(r"\[[1-4]q\]=-?[0-9.]+@\d{10}-\d{2}-\d{6}$")
QUARTERS_CSV = "top100-coverage-quarters.csv"


def detector_version(prove_py: Path) -> str:
    m = re.search(r'^DETECTOR_VERSION\s*=\s*"([^"]+)"', prove_py.read_text(), re.M)
    return m.group(1) if m else "unknown"


def resolver_versions(resolver: str, ticker: str) -> tuple[str, str]:
    """(resolver file, its resolver_version values) for this company: <dir>/<TICKER>.csv when --resolver is the
    per-company directory, else the single file's rows for this ticker. ('', '') when neither can be read."""
    p = Path(resolver) if resolver else None
    if p is None:
        return "", ""
    f = handoff.ensure(p / f"{ticker}.csv") if p.is_dir() or p.name == "resolver" else p
    if not f.is_file():
        return "", ""
    vs: list[str] = []
    with open(f, newline="") as fh:
        for r in csv.DictReader(fh):
            if r.get("ticker", ticker) == ticker and r.get("resolver_version"):
                vs.append(r["resolver_version"])
    return str(f), ";".join(sorted(set(vs)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coverage-csv", required=True)
    ap.add_argument("--company-id", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--prove-py", default="pipeline/src/scrooner_pipeline/proof/prove.py")
    ap.add_argument("--resolver", default="")
    ap.add_argument("--recert-token", default="", help="approver re-cert token path; cited in the request file")
    a = ap.parse_args()
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(a.coverage_csv, newline="") as fh:
        rd = csv.DictReader(fh)
        fields = rd.fieldnames or []
        rows = [r for r in rd if r.get("company_id") == a.company_id]
    if not rows:
        print(f"gate ERROR: no rows for company_id {a.company_id}")
        (out / "gate.json").write_text(json.dumps({"decision": "ERROR", "reason": "no rows"}))
        return 2
    ticker = rows[0]["ticker"]
    # the shown quarter cells of the same export: certification draws from them too (audit row 7)
    qpath = Path(a.coverage_csv).with_name(QUARTERS_CSV)
    if qpath.is_file():
        with open(qpath, newline="") as fh:
            rd = csv.DictReader(fh)
            quarters = [r for r in rd if r.get("company_id") == a.company_id]
            if quarters:
                fields = [*fields, *[c for c in (rd.fieldnames or []) if c not in fields]]
                rows += quarters
    else:
        print(f"gate {ticker}: no {QUARTERS_CSV} beside the export: quarter cells are not in this certification file")
    if "display" not in fields:
        print(f"gate SKIP {ticker}: coverage export has no display column yet; nothing sent")
        (out / "gate.json").write_text(json.dumps({"decision": "SKIP", "ticker": ticker, "reason": "no display column"}))
        return 3

    counts = Counter(r["display"] for r in rows)
    fails: list[str] = []
    if not counts.get("SHOWN_VALUE"):
        fails.append("no shown cells (same as gate_ready = no)")
    if counts.get("OPEN"):
        fails.append(f"{counts['OPEN']} OPEN cell(s)")
    no_loc = bad_part = bad_reason = 0
    examples: list[str] = []
    for r in rows:
        if r["display"] != "SHOWN_VALUE":
            continue
        key = f"{r['data_point']} FY{r['fiscal_year']}"
        derived_q = r.get("grain") == "Q" and (r.get("badge") or "").startswith("derived:")
        if not ACC.match(r.get("accession", "")) or not (r.get("r_page") or derived_q):
            no_loc += 1
            examples.append(f"no accession/R page: {key}")
        for p in filter(None, (r.get("parts") or "").split(";")):
            if not (QUARTER_PART if derived_q else PART).search(p.strip()):
                bad_part += 1
                examples.append(f"part without accession#R page: {key} {p[:60]}")
        if r.get("reason_code") in BAD_REASONS:
            bad_reason += 1
            examples.append(f"shown cell with {r['reason_code']}: {key}")
    if no_loc:
        fails.append(f"{no_loc} shown cell(s) without accession or R page")
    if bad_part:
        fails.append(f"{bad_part} part(s) without accession or R page")
    if bad_reason:
        fails.append(f"{bad_reason} shown cell(s) carrying a no-filing reason")

    decision = "FAIL" if fails else "PASS"
    summary = {
        "decision": decision, "ticker": ticker, "company_id": a.company_id,
        "counts": dict(counts), "fails": fails, "examples": examples[:20],
    }
    (out / "gate.json").write_text(json.dumps(summary, indent=1))
    print(f"gate {decision} {ticker}: {dict(counts)} {'; '.join(fails)}")
    for e in examples[:10]:
        print("  ", e)
    if decision != "PASS":
        return 1

    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    csv_path = out / f"{ticker}-coverage-{today}.csv"
    with open(csv_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    digest = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    res_file, res_version = resolver_versions(a.resolver, ticker)
    run_url = "{}/{}/actions/runs/{}".format(
        os.environ.get("GITHUB_SERVER_URL", "https://github.com"),
        os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_RUN_ID", ""))
    lines = [
        f"# Certification request: {ticker} (company {a.company_id}), {today}",
        "",
        "Automatic, from the top100-flow workflow gate. Method: CERTIFICATION-METHOD-2026-11-16.md. "
        "The gate checked only the mechanical conditions below; the seeded shown-cell draw and hide checks are the approver's.",
        "",
        f"- coverage csv: `data-team/strategy/certification/{csv_path.name}`",
        f"- sha256: `{digest}`",
        f"- rows: {len(rows)}",
        "- cells by display class: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())),
        f"- proof DETECTOR_VERSION: `{detector_version(Path(a.prove_py))}`",
        f"- resolver: `{a.resolver or 'unknown'}`",
        f"- resolver file: `{res_file or 'unknown'}`",
        f"- resolver_version: `{res_version or 'unknown'}`",
        f"- resolver sha256: `{hashlib.sha256(Path(res_file).read_bytes()).hexdigest() if res_file else 'unknown'}`",
        f"- code: `{os.environ.get('GITHUB_SHA', 'unknown')}`",
        f"- run: {run_url}",
        *([f"- re-cert token: `{a.recert_token}` (certified-guard passed once under this token)"] if a.recert_token else []),
        "- gate: 0 OPEN; every shown cell and part has an accession and R page; no no_public_filing_for_period or before_first_10k on a shown cell.",
        "",
    ]
    (out / f"{ticker}-request-{today}.md").write_text("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
