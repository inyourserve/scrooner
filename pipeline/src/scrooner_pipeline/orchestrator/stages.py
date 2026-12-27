"""Stage runner for the worker: maps PIPELINE.md stages onto the existing commands, unchanged.

  1 ingest   `scrooner-fsn nightly` + `load --increment` for the company's missing filings (new_filing items only);
             SEC at most SCROONER_EDGAR_MAX_RPS = 1 request/second, and only the single ingest worker runs it
  2 know     skipped: the rule store is repo files, already at the code sha this run checked out
  3 resolve  scripts/top100_flow.sh <company_id> c<company_id> (loader, structural load, tagmap plan, era guard)
  4 prove    the same flow's proof --write, display state export and verifier self-check; this stage reads the flow's
             result line and records it (a HELD_CERTIFIED / guard failure line stops stage 5)
  6 serve    rule serve.shown_cell_path@1 on: the company's metric stages (mapper/company_metrics.py), also after a
             proof_only re-prove; off: skipped with that reason
  5 certify  read-only: top100_open_shown.py + top100_gate.py on the exported coverage, then FILE a request
             (ops.certify_request + the request md in the publish folder). It never records a verdict, a registry row or a
             certificate: only the approver does (display_cert.record_verdict).

`dry_run` items run no stage that writes: stages 1 and 3 are skipped with the reason, nothing is filed.
Exit codes of top100_flow.sh: 11 docmap-load, 12 structural-load, 21 tagmap-plan, 22 tagmap-plan rolled back a company
(its "<cid>: ERROR" line: nothing written; stage 3); 31 proof, 41 era-guard
(stage 4); 2 no worktree, 13 no-filing check, 17 coverage preflight refused (nothing written), 90 zstd missing (permanent).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from scrooner_pipeline.common import handoff
from scrooner_pipeline.common.rule_flags import rule_enabled
from scrooner_pipeline.fsn_store import expectation
from scrooner_pipeline.mapper.shown_source import SHOWN_CELL_PATH_RULE

from . import cohort, display_rebuild
from .store import NO_ANNUAL, annual_ciks
from .versions import detector_version
from .worker import (
    Blocked,
    Item,
    Permanent,
    StageResult,
    Transient,
    has_flag,
    is_proof_only,
)

ROOT = Path(__file__).resolve().parents[4]
TRANSIENT = re.compile(
    r"server closed the connection|connection (?:reset|refused|timed out|to server)|could not connect|"
    r"too many clients|remaining connection slots|max client connections|MaxClientsInSessionMode|SSL SYSCALL|terminating connection|"
    r"\b(?:429|500|502|503|504)\b|Too Many Requests|Service Unavailable|Gateway Time-?out|"
    r"ReadTimeout|ConnectTimeout|temporarily unavailable|canceling statement due to statement timeout|"
    r"OperationalError|PoolTimeout",
    re.I,
)
NETWORK = re.compile(
    r"ConnectError|NetworkError|RemoteProtocolError|ReadError|TimeoutException", re.I
)


def _accessions(versions) -> set[str]:
    """Every accession the item's merged events name (versions: {cause: [event versions, ...]})."""
    out: set[str] = set()
    if isinstance(versions, dict):
        for k, v in versions.items():
            out |= set(v) if k == "accessions" else _accessions(v)
    elif isinstance(versions, list):
        for v in versions:
            out |= _accessions(v)
    return out


FLOW_STAGE = {11: 3, 12: 3, 21: 3, 22: 3, 31: 4, 41: 4}
# a flow exit whose permanent error class is named (not exit_<n>): the exception queue groups by it
FLOW_ERROR_CLASS = {16: "check_refresh_error", 22: "tagmap_plan_error"}
FLOW_PERMANENT = {
    2: "no_worktree",
    13: "no_filing_check_failed",
    17: "coverage_preflight_refused",
    90: "zstd_missing",
}


def classify(code: int, tail: str, stage: int) -> Exception:
    """Transient when the log shows a network/pooler/rate-limit signature, else Permanent with the exit code."""
    msg = f"exit {code}: {tail.strip()[-1500:]}"
    if code in FLOW_PERMANENT:
        return Permanent(msg, FLOW_PERMANENT[code], stage)
    if TRANSIENT.search(tail):
        return Transient(msg, "transient", stage)
    return Permanent(msg, FLOW_ERROR_CLASS.get(code, f"exit_{code}"), stage)


# monotonic deadline of the whole worker run (set by `work`): a stage subprocess must not outlive the run's wall clock
# (2026-12-25: a 6 h subprocess timeout ran past the 300 min wall clock and the 345 min job cap, silently)
WALL_DEADLINE: float | None = None


def _cap_timeout(timeout: int) -> int:
    if WALL_DEADLINE is None:
        return timeout
    return max(60, min(timeout, int(WALL_DEADLINE - time.monotonic())))


def _kill_group(p: subprocess.Popen, grace: float = 5.0) -> None:
    """SIGTERM the child's whole process group, wait a short grace, then SIGKILL it."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            try:
                p.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                continue
            # the leader may exit on TERM while a grandchild ignores it: still send KILL to the group
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    p.wait()


def sh(
    cmd: list[str],
    *,
    log: Path,
    env: dict[str, str] | None = None,
    cwd: Path = ROOT,
    timeout: int = 6 * 3600,
) -> tuple[int, str]:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as fh:
        # own process group: on a timeout the whole tree (uv -> scrooner-proof / flow children) dies, not only the direct
        # child, so no grandchild keeps a DB session open (the never-reaped sessions of the 2026-12 pooler outage)
        p = subprocess.Popen(
            cmd,
            cwd=cwd,
            env={**os.environ, **(env or {})},
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            code = p.wait(timeout=_cap_timeout(timeout))
        except subprocess.TimeoutExpired:
            _kill_group(p)
            return 124, "command timed out (ReadTimeout)"
    return code, log.read_text(errors="replace")[-4000:]


class FlowRunner:
    def __init__(
        self,
        conn,
        members: dict[str, cohort.Member],
        out: Path,
        *,
        root: Path = ROOT,
        run: Callable[..., tuple[int, str]] = sh,
        fsn_cmd: list[str] | None = None,
        run_url: str = "",
    ):
        self.conn, self.members, self.out, self.root, self.run_cmd = (
            conn,
            members,
            out,
            root,
            run,
        )
        self.fsn = fsn_cmd or ["uv", "run", "--project", "pipeline", "scrooner-fsn"]
        self.proof_cmd = ["uv", "run", "--project", "pipeline", "scrooner-proof"]
        self.metrics_cmd = [
            "uv",
            "run",
            "--project",
            "pipeline",
            "python",
            "-m",
            "scrooner_pipeline.mapper.company_metrics",
        ]
        self.run_url = run_url

    def member(self, item: Item) -> cohort.Member:
        m = self.members.get(item.cik)
        if m is None:
            raise Permanent(
                f"cik {item.cik} is not in the cohort of this run", "not_in_cohort"
            )
        return m

    def run(self, stage: int, item: Item) -> StageResult:
        if is_proof_only(
            item.versions
        ):  # a re-prove job: stage 4, then the metrics of the changed cells (stage 6); nothing is filed
            if stage == 4:
                return self.proof_only(item)
            if stage != 6:
                return StageResult(
                    "skipped", {"reason": "proof_only job: stages 4 and 6 only"}
                )
        return getattr(self, f"stage{stage}")(item)

    def proof_only(self, item: Item) -> StageResult:
        """scrooner-proof run --ciks <cik> --write: rule-scoped (only cells with no current row or a changed rule are
        written; DISAGREE rows of an old detector version are re-judged). The company's fsn.filing_check rows are refreshed
        first (refresh_checks); apart from those it writes analytics.cell_proof (and the display state derived from it,
        refresh_display): no canonical_fact, no served versions. One company per item, one process at a time."""
        m = self.member(item)
        log = self.out / f"proof-{m.company_id}.log"
        rep = self.out / f"proof-{m.company_id}.jsonl"
        checks = self.refresh_checks(
            m
        )  # raises: never prove against stale filing checks
        code, tail = self.run_cmd(
            [
                *self.proof_cmd,
                "run",
                "--ciks",
                m.cik,
                "--report",
                str(rep),
                "--write",
                "--statement-timeout",
                "5min",
                *(["--only-stale"] if has_flag(item.versions, "only_stale") else []),
                *(["--full"] if has_flag(item.versions, "full") else []),
            ],
            log=log,
            env={"PGOPTIONS": "-c statement_timeout=900000"},
            cwd=self.root,
        )
        if code != 0:
            raise classify(code, tail, 4)
        line = next(
            (ln for ln in reversed(tail.splitlines()) if "cell-proof:" in ln), ""
        )
        if not line:
            raise Permanent(
                "proof exited 0 without a cell-proof summary line",
                "no_proof_summary",
                4,
            )
        refreshed = self.refresh_display(m)
        result = {
            "summary": line[:400],
            "filing_checks": checks,
            "display_refresh": refreshed,
        }
        review = self.review_sync(m)
        if review:
            result["review_sync"] = review
        return StageResult("done", result)

    def refresh_checks(self, m: cohort.Member) -> str:
        """fsn_store.checks --apply for this company before its proof: fsn.filing_check is written at FSN load by that
        day's checker and the proof reads it, so without this a re-prove judges cells against stale checks. Any failure
        fails the stage, and the company is not proven. A proof_only item is one company, so this is one call per item."""
        code, tail = self.run_cmd(
            [
                "uv",
                "run",
                "--project",
                "pipeline",
                "python",
                "-m",
                "scrooner_pipeline.fsn_store.checks",
                "--company-ids",
                str(m.company_id),
                "--apply",
                "--statement-timeout",
                "10min",
            ],
            log=self.out / f"checks-{m.company_id}.log",
            cwd=self.root,
        )
        if code != 0:
            raise classify(code, tail, 4)
        line = next(
            (
                ln
                for ln in reversed(tail.splitlines())
                if f"filing-check refresh {m.company_id}:" in ln
            ),
            "",
        )
        if not line:
            raise Permanent(
                "filing-check refresh exited 0 without its summary line",
                "no_check_refresh",
                4,
            )
        return line[:400]

    def review_sync(self, m: cohort.Member) -> str:
        """Reviewer Desk status sync (migration 0151): after this company's proofs and display state are fresh, mark the
        reviewer changes whose cell is now PROVEN with the expected value as live. OFF unless REVIEW_INTAKE=on, and never
        fails the stage: it only appends review.change_status rows, so a failure is reported and the next run retries."""
        if os.environ.get("REVIEW_INTAKE", "off").lower() != "on":
            return ""
        code, tail = self.run_cmd(
            [
                "uv",
                "run",
                "--project",
                "pipeline",
                "python",
                "-m",
                "scrooner_pipeline.review.review_intake",
                "--sync",
                "--company-ids",
                str(m.company_id),
            ],
            log=self.out / f"review-sync-{m.company_id}.log",
            env={"PGOPTIONS": "-c statement_timeout=60000"},
            cwd=self.root,
        )
        last = (tail.strip().splitlines() or [""])[-1][:200]
        return last if code == 0 else f"review sync failed (exit {code}): {last}"

    def refresh_display(self, m: cohort.Member) -> str:
        """A re-prove changes verdicts, and cell_display_state, the open-shown file and the exceptions queue are derived from
        them: without this the counts never move (2026-11-30: a proof-only run wrote cell_proof and left every UNCHECKED cell
        listed as open). Rebuilds this company's coverage (read-only on its own connection), upserts analytics.cell_display_state,
        and writes its open-shown file into .runs/top100_flow/publish_c<id>/ for the publish step; the queue follows
        cell_display_state / open-shown (exception_queue sync). Idempotent; a failure is retried like any stage 4 failure."""
        cov = self.out / f"coverage-{m.company_id}"
        cov.mkdir(parents=True, exist_ok=True)
        rank_src = os.environ.get("TOP100_RANK_SOURCE")
        code, tail = self.run_cmd(
            [
                "uv",
                "run",
                "--project",
                "pipeline",
                "python",
                "pipeline/scripts/top100_coverage.py",
                str(cov),
                "--write-display-state",
                "--company-ids",
                str(m.company_id),
                *(["--rank-source", rank_src] if rank_src else []),
            ],
            log=self.out / f"coverage-{m.company_id}.log",
            env={
                "PYTHONPATH": "pipeline/src",
                "PGOPTIONS": "-c statement_timeout=900000",
            },
            cwd=self.root,
        )
        if code != 0:
            raise classify(code, tail, 4)
        pub = self.root / f".runs/top100_flow/publish_c{m.company_id}"
        pub.mkdir(parents=True, exist_ok=True)
        code, tail = self.run_cmd(
            [
                "python3",
                "-I",
                "scripts/ci/top100_open_shown.py",
                str(cov),
                str(m.company_id),
                str(pub),
            ],
            log=pub / "open_shown.log",
            cwd=self.root,
        )
        if code != 0:
            raise classify(code, tail, 4)
        return (tail.strip().splitlines() or [""])[-1][:200]

    # --- stages -----------------------------------------------------------------------------------------------
    def stage1(self, item: Item) -> StageResult:
        if item.dry_run:
            return StageResult("skipped", {"reason": "dry_run"})
        d = self.out / f"ingest-{item.cik}"
        env = {"SCROONER_EDGAR_MAX_RPS": "1"}
        code, tail = self.run_cmd(
            [
                *self.fsn,
                "nightly",
                "--out",
                str(d / "companies"),
                "--ciks",
                item.cik,
                "--since",
                "2014-01-01",
                "--max-minutes",
                "60",
                "--report",
                str(d / "nightly.json"),
            ],
            log=d / "nightly.log",
            env=env,
            cwd=self.root,
        )
        if code != 0:
            raise classify(code, tail, 1)
        built = d / "companies" / "ciks.txt"
        ciks = built.read_text().strip() if built.exists() else ""
        if not ciks:
            return self._ingest_result(item, d / "nightly.json", 0)
        code, tail = self.run_cmd(
            [
                *self.fsn,
                "load",
                "--companies",
                str(d / "companies"),
                "--ciks",
                ciks,
                "--increment",
                "--report",
                str(d / "load.json"),
            ],
            log=d / "load.log",
            env=env,
            cwd=self.root,
        )
        if code != 0:
            raise classify(code, tail, 1)
        return self._ingest_result(item, d / "nightly.json", len(ciks.split(",")))

    def _ingest_result(self, item: Item, report: Path, built: int) -> StageResult:
        """Stage 1 is done only when the accessions it was asked for are in fsn.filing (2026-12-25: exit code alone
        recorded done on 1,486 rows that built nothing). A miss a retry can fix (deferred, network, built but not
        loaded) is Transient; a miss a retry cannot fix (the filing will not convert, or the nightly never selects
        it) gets an ops.exception_queue row and the stage is recorded skipped, so the company's loaded filings still
        go through the later stages."""
        if not report.is_file():
            raise Permanent(
                f"the nightly exited 0 without its report {report.name}",
                "no_ingest_report",
                1,
            )
        data = json.loads(report.read_text())
        selected = {f["accession"] for f in data.get("filings", [])}
        asked = selected | _accessions(item.versions)
        # filings with no XBRL are recorded with their evidence (fsn_store/expectation.py): nothing to wait for
        expected = sorted(asked - expectation.recorded(self.conn, sorted(asked)))
        have = {
            r[0]
            for r in self.conn.execute(
                "select accession from fsn.filing where accession = any(%s)",
                (expected,),
            ).fetchall()
        }
        missing = [a for a in expected if a not in have]
        unselected = [a for a in missing if a not in selected]
        if unselected:
            out_of_window = self._excluded_accessions(item.cik, unselected)
            missing = [a for a in missing if a not in out_of_window]
        if not missing:
            return StageResult("done", {"built": built, "checked": len(expected)})
        errors = {f["accession"]: f["error"] for f in data.get("failed", [])}
        deferred = {f["accession"] for f in data.get("deferred", [])}
        retry: dict[str, str] = {}
        dead: dict[str, str] = {}
        for a in missing:
            if a in deferred:
                retry[a] = "deferred by the fetch budget"
            elif a in errors:
                fixable = TRANSIENT.search(errors[a]) or NETWORK.search(errors[a])
                (retry if fixable else dead)[a] = f"build failed: {errors[a]}"
            elif a in selected:
                retry[a] = "built but not in fsn.filing after the load"
            else:
                dead[a] = (
                    "not selected by the nightly (no periodic core.filing row of this company since 2014)"
                )
        if retry:
            raise Transient(
                f"ingest_miss: {len(retry)} of {len(expected)} accessions not in fsn.filing: "
                + "; ".join(f"{a} ({why[:200]})" for a, why in sorted(retry.items())),
                "transient",
                1,
            )
        self._queue_ingest_miss(item, dead)
        return StageResult(
            "skipped",
            {"reason": "ingest_miss", "built": built, "missing": dead},
        )

    def _excluded_accessions(self, cik: str, accessions: list[str]) -> set[str]:
        """Filings inside one of the company's 'exclude' history windows: another entity's, never loaded."""
        if (
            self.conn.execute(
                "select to_regclass('core.company_history_source')"
            ).fetchone()[0]
            is None
        ):
            return set()
        rows = self.conn.execute(
            """select f.accession_number from core.filing f
               join core.company c on c.id = f.company_id
               join core.company_history_source h on h.company_id = c.id and h.relation = 'exclude'
                    and f.period_of_report between h.valid_from and h.valid_to
               where c.cik = %s and f.accession_number = any(%s)""",
            (cik.zfill(10), accessions),
        ).fetchall()
        return {r[0] for r in rows}

    def _queue_ingest_miss(self, item: Item, missing: dict[str, str]) -> None:
        from scrooner_pipeline.certification import exception_queue as eq

        eq.load(
            self.conn,
            [
                eq.Row(
                    idempotency_key=f"DEAD_LETTER|{item.cik}|ingest_miss|{accession}",
                    kind="DEAD_LETTER",
                    cell_key=f"cik:{item.cik}",
                    root_cause_family="ingest:not_in_fsn_store",
                    owner_lane="data_engineer",
                    cik=item.cik,
                    detail=f"{accession}: {why[:500]}",
                )
                for accession, why in sorted(missing.items())
            ],
            True,
        )

    def stage2(self, item: Item) -> StageResult:
        return StageResult(
            "skipped",
            {"reason": "rule store is repo files at the checked-out code sha"},
        )

    def stage3(self, item: Item) -> StageResult:
        m = self.member(item)
        if item.dry_run:
            return StageResult(
                "skipped", {"reason": "dry_run: the flow writes production rows"}
            )
        if not m.ticker.strip():
            # a resolver file is named by its ticker, so a rank-source row without one can never leave blocked_on_resolver
            # (17 items asked for "resolver/.csv", 2026-12-06): a visible dead letter that names the missing input instead.
            # cohort.summary_members no longer plans such rows (2026-12-21); this guards a hand-made cohort.
            raise Permanent(
                f"company {m.company_id} (cik {m.cik}) rank {m.rank} has no ticker in the rank source ({cohort.SUMMARY}); "
                "the resolver names its output by ticker",
                "cohort_no_ticker",
                3,
            )
        if not cohort.in_rank_source(m.company_id, self.root):
            raise Permanent(
                f"company {m.company_id} ({m.ticker}) rank {m.rank} is not in the rank source top100_coverage reads "
                f"({cohort.SUMMARY}); give the run a universe file (TOP100_RANK_SOURCE) that holds it",
                "cohort_unsupported",
                3,
            )
        if not handoff.ensure(
            self.root / f"data-team/tags/line_map/resolver/{m.ticker}.csv"
        ).is_file():
            if m.cik not in annual_ciks(self.conn, [m.cik]):
                # the resolver reads annual filings only: no refresh batch can write this file until one is loaded
                raise Blocked(f"{m.ticker}: {NO_ANNUAL}", "blocked_on_ingest")
            # not a failure: the resolver-data-refresh batch (dispatched by the plan job, rank order) writes the file
            raise Blocked(
                f"{m.ticker} has no resolver/{m.ticker}.csv yet", "blocked_on_resolver"
            )
        log = self.out / f"flow-{m.company_id}.log"
        code, tail = self.run_cmd(
            ["zsh", "scripts/top100_flow.sh", str(m.company_id), f"c{m.company_id}"],
            log=log,
            env={
                "TOP100_CI": os.environ.get("TOP100_CI", "1"),
                "TOP100_RANK_SOURCE": os.environ.get("TOP100_RANK_SOURCE")
                or str(self.root / cohort.SUMMARY),
            },
            cwd=self.root,
        )
        if code != 0:
            self._rebuild_after_flow(m)
            raise classify(code, tail, FLOW_STAGE.get(code, 3))
        return StageResult("done", {"log": str(log)})

    def _rebuild_after_flow(self, m: cohort.Member) -> None:
        """The flow rebuilds the display state itself on any exit; a flow killed on the stage timeout (or whose rebuild
        failed) leaves its facts_dirty marker. Then rebuild here, else queue a proof_only re-run. Never replaces the flow's
        own error."""
        marker = self.root / f".runs/top100_flow/run_c{m.company_id}/facts_dirty"
        if not marker.is_file():
            return
        try:
            self.refresh_display(m)
            marker.unlink()
        except Exception as e:  # noqa: BLE001 - the flow's error is the one raised
            print(
                f"display rebuild after a failed flow failed for {m.company_id}: {e}",
                flush=True,
            )
            display_rebuild.request(self.conn, [m.company_id])

    def _flow_line(self, company_id: int) -> str:
        f = self.root / ".runs/top100_flow/flow_results.tsv"
        if not f.exists():
            return ""
        lines = [
            ln
            for ln in f.read_text().splitlines()
            if ln.split("\t")[1:2] == [str(company_id)]
        ]
        return lines[-1] if lines else ""

    def stage4(self, item: Item) -> StageResult:
        m = self.member(item)
        if item.dry_run:
            return StageResult("skipped", {"reason": "dry_run"})
        line = self._flow_line(m.company_id)
        if not line:
            raise Permanent(
                "the flow exited 0 but wrote no result line", "no_result_line", 4
            )
        run = self.root / f".runs/top100_flow/run_c{m.company_id}"
        if not any(
            (run / d / "top100-coverage-summary.csv").is_file()
            for d in ("coverage_held", "coverage")
        ):
            # the flow swallows a failed coverage export (its own result line is a traceback): name the real cause
            txt = run / "coverage.txt"
            tail = (
                txt.read_text(errors="replace")[-1500:]
                if txt.is_file()
                else "no coverage.txt"
            )
            raise classify(1, f"coverage export produced no summary: {tail}", 4)
        held = re.search(
            r"HELD_CERTIFIED_COMPANY|HELD_CERTIFIED|RESTORE_FAILED|REPROOF_FAILED|GUARD_ERROR|NOCSV|NO_RESULT_LINE",
            line,
        )
        return StageResult(
            "done",
            {
                "flow_line": line.split("\t", 2)[-1],
                "held": held.group(0) if held else None,
                "gate_ready": " GATE_READY" in line,
            },
        )

    def stage6(self, item: Item) -> StageResult:
        """A changed cell changes metrics: recompute this company's metric values from the proven cells."""
        # an authority flip left metric rows citing a fact that lost authority: recompute whatever the flag says
        if not rule_enabled(SHOWN_CELL_PATH_RULE) and not has_flag(
            item.versions, "recompute_metrics"
        ):
            return StageResult(
                "skipped",
                {
                    "reason": f"flag off: {SHOWN_CELL_PATH_RULE} (metrics not recomputed)"
                },
            )
        if item.dry_run:
            return StageResult(
                "skipped", {"reason": "dry_run: metrics write production rows"}
            )
        m = self.member(item)
        log = self.out / f"metrics-{m.company_id}.log"
        code, tail = self.run_cmd(
            [
                *self.metrics_cmd,
                "--cik",
                m.cik,
            ],
            log=log,
            cwd=self.root,
            timeout=1800,
        )
        if code != 0:
            raise classify(code, tail, 6)
        line = next(
            (ln for ln in reversed(tail.splitlines()) if "company-metrics:" in ln), ""
        )
        if not line:
            raise Permanent(
                "metrics exited 0 without a summary line", "no_metrics_summary", 6
            )
        return StageResult("done", {"summary": line[:400]})

    @staticmethod
    def _summary_note(cv: Path, company_id: int) -> str:
        """The company's coverage-summary note (the verifier self-check writes why it is not gate-ready there)."""
        p = cv / "top100-coverage-summary.csv"
        if not p.is_file():
            return "flow line NOT_GATE_READY (no coverage summary)"
        with open(p, newline="") as fh:
            for r in csv.DictReader(fh):
                if r.get("company_id") == str(company_id):
                    return "flow line NOT_GATE_READY: " + (r.get("note") or "")
        return "flow line NOT_GATE_READY (company not in the coverage summary)"

    def stage5(self, item: Item) -> StageResult:
        m = self.member(item)
        if item.dry_run:
            return StageResult("skipped", {"reason": "dry_run: nothing is filed"})
        s4 = self.conn.execute(
            "select detail from ops.work_item_stage where work_item_id = %s and stage = 4",
            (item.id,),
        ).fetchone()
        d4 = (s4[0] if s4 else {}) or {}
        o = self.root / f".runs/top100_flow/run_c{m.company_id}"
        cv = o / "coverage_held" if (o / "coverage_held").is_dir() else o / "coverage"
        pub = self.root / f".runs/top100_flow/publish_c{m.company_id}"
        pub.mkdir(parents=True, exist_ok=True)
        # the open-shown file is evidence, written for a held company too (its export is the restored state): the canary
        # gate reads it, and a missing file blocked a held company as "no evidence" (canary 2026-12-05 8a42f6a88e90)
        self.run_cmd(
            [
                "python3",
                "-I",
                "scripts/ci/top100_open_shown.py",
                str(cv),
                str(m.company_id),
                str(pub),
            ],
            log=pub / "open_shown.log",
            cwd=self.root,
        )  # exit 2 = no export: reported by the gate below
        if d4.get("held"):
            return StageResult(
                "skipped",
                {"reason": f"flow line {d4['held']}: a held company files no request"},
            )
        res = self.root / "data-team/tags/line_map/resolver"
        handoff.ensure(res / f"{m.ticker}.csv")  # the gate reads this file itself
        code, tail = self.run_cmd(
            [
                "python3",
                "-I",
                "scripts/ci/top100_gate.py",
                "--coverage-csv",
                str(cv / "top100-coverage.csv"),
                "--company-id",
                str(m.company_id),
                "--out-dir",
                str(pub),
                "--resolver",
                str(res),
            ],
            log=pub / "gate.log",
            cwd=self.root,
        )
        gate = {}
        if (pub / "gate.json").exists():
            gate = json.loads((pub / "gate.json").read_text())
        decision = gate.get("decision", "ERROR")
        if code == 2 or decision == "ERROR":
            raise Permanent(f"gate error: {tail.strip()[-300:]}", "gate_error", 5)
        if decision != "PASS":
            return StageResult(
                "done",
                {
                    "decision": decision,
                    "reason": gate.get("reason", "")[:300],
                    "filed": False,
                },
            )
        if not d4.get("gate_ready"):
            # the file gate passed but the flow line says NOT_GATE_READY: the verifier self-check opened cells, found a
            # company-level failure or could not run. A request then sends the approver evidence the verifier's own
            # checks never cleared (29 such PASS rows by 2026-12-06, LLY's among them), so nothing is filed.
            return StageResult(
                "done",
                {
                    "decision": "NOT_GATE_READY",
                    "reason": self._summary_note(cv, m.company_id)[:300],
                    "filed": False,
                },
            )
        csvs = sorted(pub.glob(f"{m.ticker}-coverage-*.csv"))
        reqs = sorted(pub.glob(f"{m.ticker}-request-*.md"))
        if not csvs or not reqs:
            raise Permanent(
                "gate said PASS but wrote no coverage csv / request md",
                "gate_files_missing",
                5,
            )
        sha = hashlib.sha256(csvs[-1].read_bytes()).hexdigest()
        judge = f"{detector_version(self.root)}+gate@1"
        path = f"data-team/strategy/approvals/requests/{reqs[-1].name}"
        cur = self.conn.execute(
            """insert into ops.certify_request (work_item_id, ticker, coverage_sha256, judge_version, request_path)
               values (%s, %s, %s, %s, %s) on conflict (ticker, coverage_sha256, judge_version) do nothing returning id""",
            (item.id, m.ticker, sha, judge, path),
        )
        new = cur.fetchone() is not None
        return StageResult(
            "done",
            {
                "decision": "PASS",
                "filed": new,
                "request_path": path,
                "coverage_sha256": sha,
            },
        )
