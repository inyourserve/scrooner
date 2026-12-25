"""The backtest for one proposed company rule (LEARNING-SYSTEM section 4): data-team/tags/exam/tools/backtest.py with the
proposed row appended to a COPY of the rules directory as the candidate, graded only on that company's answer-key docmap.
Interface `run(rule_row, ticker) -> BacktestResult`; tests inject a fake. A company with no hand-verified key row grades
0 rows: that is reported as such, never as a pass of anything."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from scrooner_pipeline.review.rules_inbox import ROOT, RULES_DIR, STORE_COLUMNS

SUMMARY = re.compile(r"compared (\d+);.*?r->w (\d+); w->r (\d+); net ([+-]?\d+)")


@dataclass(frozen=True)
class BacktestResult:
    ok: bool  # exit code 0: no regression in a graduated class, net gain when anything flipped
    compared: int  # answer-key rows graded for both baseline and candidate
    regressions: int  # right -> wrong
    gains: int  # wrong -> right
    detail: str
    # The rule must actually change the company's prediction: the proposed data point is predicted `mapped` from the
    # proposed tag. A clean backtest of a rule that changes nothing proves nothing (AAPL test 2026-12-25: a label demote
    # overrode the company override, and a wrong mapping changed no pick, so both "passed" with 0 regressions).
    applied: bool = False
    applied_detail: str = ""


def parse_summary(stdout: str, exit_code: int) -> BacktestResult:
    m = SUMMARY.search(stdout)
    fails = [ln[5:] for ln in stdout.splitlines() if ln.startswith("FAIL ")]
    if not m:
        return BacktestResult(False, 0, 0, 0, "the backtest printed no summary line")
    n, r2w, w2r = int(m.group(1)), int(m.group(2)), int(m.group(3))
    text = (
        f"backtest graded {n} key rows of this company: {w2r} fixed, {r2w} regressions"
    )
    if fails:
        text += "; " + "; ".join(fails[:2])
    return BacktestResult(exit_code == 0, n, r2w, w2r, text)


class SubprocessBacktester:
    def __init__(
        self, repo: Path = ROOT, keys_src: Path | None = None, timeout_s: int = 900
    ):
        self.repo = repo
        self.keys_src = keys_src or Path(
            os.environ.get("REVIEW_BACKTEST_KEYS_DIR")
            or repo / "data-team/companies/reads"
        )
        self.timeout_s = timeout_s

    def run(self, rule_row: dict, ticker: str) -> BacktestResult:
        tool = self.repo / "data-team/tags/exam/tools/backtest.py"
        if not tool.is_file():
            return BacktestResult(
                False, 0, 0, 0, "the backtest tool is not in this checkout"
            )
        with tempfile.TemporaryDirectory(prefix="review-backtest-") as tmp:
            work = Path(tmp)
            keys = work / "keys"
            keys.mkdir()
            found = sorted(self.keys_src.glob(f"{ticker}-docmap-*.csv"))
            for f in found:
                shutil.copy(f, keys / f.name)
            if not found:
                return BacktestResult(
                    True,
                    0,
                    0,
                    0,
                    "no answer-key docmap exists for this company, so the backtest graded 0 rows",
                    applied=False,
                    applied_detail="there is no answer key for this company to test the rule against",
                )
            rules = work / "rules"
            shutil.copytree(
                RULES_DIR if self.repo == ROOT else self.repo / "data-team/tags/rules",
                rules,
                ignore=shutil.ignore_patterns("retired", "__pycache__"),
            )
            company = rules / "company.csv"
            if company.read_bytes()[-1:] != b"\n":
                company.write_bytes(company.read_bytes() + b"\n")
            with open(company, "a", newline="") as fh:
                csv.DictWriter(
                    fh, STORE_COLUMNS, lineterminator="\n", extrasaction="ignore"
                ).writerow(rule_row)
            cmd = [sys.executable, str(tool), "--baseline", str(self.repo), "--candidate", str(self.repo),
                   "--candidate-rules", str(rules), "--keys-dir", str(keys), "--work-dir", str(work / "w"),
                   "--out", str(work / "out"), "--workers", "2"]  # fmt: skip
            try:
                r = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                    cwd=self.repo,
                )
            except subprocess.TimeoutExpired:
                return BacktestResult(
                    False, 0, 0, 0, f"the backtest did not finish in {self.timeout_s} s"
                )
            result = parse_summary(r.stdout, r.returncode)
            applied, why = rule_applied(
                work / "w" / "candidate" / f"{ticker}-prediction.csv", rule_row
            )
            return replace(result, applied=applied, applied_detail=why)


def rule_applied(prediction_csv: Path, rule_row: dict) -> tuple[bool, str]:
    """Did the candidate predict the rule's data point as `mapped` from the rule's tag? Returns (yes, plain reason)."""
    dp = rule_row["data_point"]
    tag = json.loads(rule_row["when"]).get("tag", "")
    if not prediction_csv.is_file():
        return False, "the backtest wrote no prediction for this company"
    with open(prediction_csv, newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r.get("data_point") == dp]
    if not rows:
        return False, f"the engine makes no prediction for {dp} at this company"
    p = rows[0]
    tags = {t.split(":")[-1] for t in (p.get("tags") or "").split(";") if t}
    if p.get("status") == "mapped" and tag in tags:
        return True, f"the engine now maps {dp} from {tag}"
    return False, (
        f"with the rule the engine still predicts {dp} as {p.get('status') or 'nothing'}"
        f" from {p.get('tags') or 'no tag'} ({p.get('rule') or 'no rule named'})"
    )
