"""The single exceptions queue (PIPELINE.md section 4, step M5): loader, close and report for ops.exception_queue (0135).

Builds queue rows from today's separate sources (the live proof and display state, plus files in the repo):

  OPEN         live analytics.cell_display_state, display = OPEN (family "LIVE:<proof verdict>:<reason_code>", owner
               resolver, one row per cell); data-team/strategy/open-shown/*.csv only enriches the family where it lists the cell
  DISAGREE     live analytics.cell_proof: a template cell whose latest proof is DISAGREE; family = reason_code, owner proof
  SAMPLE_FAIL  approvals/registry.csv, the latest row per ticker when its verdict is FAIL (owner verifier);
               also approvals/reads/*.csv rows with verdict MISMATCH
  NEEDS_READ   approvals/reads/*.csv rows with verdict NEEDS_READ or REVIEW (owner approver, per the 2026-11-28 review)
  CENSUS_FAIL  (cert withdrawal) approvals/regressions/<TICKER>-<date>.md, the weekly certified re-check: the latest file
               per ticker while the registry still says PASS on the sha the file names (owner approver)
  DRILL_MISS   data-team/tags/rules/inbox/drill-auto.csv rows whose STATUS.csv status is open (owner tag_expert);
               cells_affected from the note's cells=N
  DEAD_LETTER  data-team/tags/line_map/refresh-failures/*.md (a refused resolver refresh; owner data_engineer);
               companies of refresh-state/refused.csv refused MAX_REFUSALS times (closed when the ledger drops them)
  CENSUS_FAIL  no persisted source exists yet (stage 5 prints census results only inside the certificate); rows arrive through
               --extra-csv (the Row column names) until stage 5 writes them directly. Orchestrator dead letters the same way.

INCREMENTAL (the default of the sync): the OPEN/DISAGREE cells of only the companies whose display state was rewritten,
or whose proofs the proof writer changed (proof/marker.py), since the watermark (ops.pipeline_event, source
exception_queue.watermark) are read, upserted and closed; every other kind is synced whole. A full pass over every
company (`load --apply --sync-closed --full`) commits FULL_SLICE companies at a time, the ones seen longest ago first: it
needs no quiet database, and a pass that stops early keeps its work and is taken up where it stopped by the next one. Not
seen by an incremental run: a company whose display rows were all deleted, and a cell_proof change made outside the
proof writer (SQL by hand, or proof code older than the marker); run `--full` for those.

The key of an OPEN/DISAGREE item is the cell (no sha: the display state is rebuilt on every run). The key of a stage 5 item is
ticker + coverage_sha256 + judge version (a new sha is a new item; the old one closes when the check passes on it).

Usage (from the repo root, PYTHONPATH=pipeline/src):
  python3 -m scrooner_pipeline.certification.exception_queue load --dry-run [--db-url URL]
  python3 -m scrooner_pipeline.certification.exception_queue load --apply --db-url "$DATABASE_URL"
  python3 -m scrooner_pipeline.certification.exception_queue report --db-url "$DATABASE_URL"
  python3 -m scrooner_pipeline.certification.exception_queue orphans --db-url "$DATABASE_URL"
  python3 -m scrooner_pipeline.certification.exception_queue close KEY --by who --rule-id R --test-path P

--apply needs migration 0135 applied first (founder's typed words); one transaction, batched, statement_timeout set.
"""

from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from collections.abc import Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from scrooner_pipeline.certification import registry_check
from scrooner_pipeline.common import handoff
from scrooner_pipeline.common.cell_contract import base_name_sql
from scrooner_pipeline.orchestrator import refusals
from scrooner_pipeline.orchestrator.store import versions_hash
from scrooner_pipeline.proof.marker import PROOF_EVENT_KEY, PROOF_EVENT_SOURCE

ROOT = Path(__file__).resolve().parents[4]
KINDS = (
    "OPEN",
    "DISAGREE",
    "CENSUS_FAIL",
    "SAMPLE_FAIL",
    "NEEDS_READ",
    "DRILL_MISS",
    "DEAD_LETTER",
)
LANES = ("resolver", "proof", "verifier", "tag_expert", "approver", "data_engineer")
CHUNK = 1000
STATEMENT_TIMEOUT_MS = 120_000
UNRECORDED_JUDGE = "unrecorded"  # registry.csv has no judge-version column yet
# per-company OPEN cells, rewritten by every flow/orchestrator run; they only enrich the live rows' family
OPEN_SHOWN = "data-team/strategy/open-shown"
REGISTRY = "data-team/strategy/approvals/registry.csv"
READS = "data-team/strategy/approvals/reads"
REGRESSIONS = "data-team/strategy/approvals/regressions"
RECHECK_JUDGE = "certified_recheck_v1"
_REGRESSION_FILE = re.compile(r"([A-Z][A-Z.\-]*)-(\d{4}-\d{2}-\d{2})\.md")
_CERTIFIED_SHA = re.compile(
    r"^- certified coverage sha256: `([0-9a-f]{64})`", re.MULTILINE
)
DRILL = "data-team/tags/rules/inbox/drill-auto.csv"
STATUS = "data-team/tags/rules/inbox/STATUS.csv"
FAILURES = "data-team/tags/line_map/refresh-failures"
REFUSED_PREFIX = "DEAD_LETTER|resolver_refused|"


@dataclass(frozen=True)
class Row:
    idempotency_key: str
    kind: str
    cell_key: str
    root_cause_family: str
    owner_lane: str
    ticker: str | None = None
    cik: str | None = None
    company_id: int | None = None
    data_point: str | None = None
    period_end: str | None = None
    cells_affected: int = 1
    detail: str | None = None
    source_sha: str | None = None
    source_path: str | None = None
    evidence_locator: str | None = None
    judge_version: str | None = None


COLUMNS = tuple(Row.__dataclass_fields__)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _blank(v) -> str | None:
    v = (v or "").strip()
    return v or None


def _dec(v) -> str | None:
    try:
        return format(Decimal(v), "f")
    except (InvalidOperation, TypeError):
        return None


def _open_cell_row(r: dict, sha: str, path: str) -> Row:
    disagree = r["class"] == "DISAGREE"
    kind = "DISAGREE" if disagree else "OPEN"
    code = r["reason_code"] or "no_reason_code"
    family = code if disagree else f"{r['class']}:{code}"
    cell = f"{r['data_point']}|{r['fiscal_year']}|{r['period_end']}"
    loc = " ".join(x for x in (r["accession"], r["r_page"]) if x) or None
    val = _dec(r["shown_value"])
    detail = (
        f"proof_verdict={r['proof_verdict']}"
        if "proof_verdict" in r
        else f"work={r.get('work', '')}"
    )
    return Row(
        idempotency_key=f"{kind}|{r['company_id']}|{cell}",
        kind=kind,
        cell_key=cell,
        root_cause_family=family,
        owner_lane="proof" if disagree else "resolver",
        ticker=r["ticker"],
        company_id=int(r["company_id"]),
        data_point=r["data_point"],
        period_end=r["period_end"] or None,
        detail=detail + (f" shown_value={val}" if val else ""),
        source_sha=sha,
        source_path=path,
        evidence_locator=loc,
    )


def coverage_rows(root: Path = ROOT, tickers: set[str] | None = None) -> list[Row]:
    """OPEN and DISAGREE cells of the per-company open-shown files (the flow and the orchestrator rewrite one per company; a
    company without a file has no open cell). `tickers`: only those companies' files."""
    out: list[Row] = []
    for f in handoff.files(root / OPEN_SHOWN):
        if tickers is not None and f.stem not in tickers:
            continue
        sha, rel = _sha(f), f"{OPEN_SHOWN}/{f.name}"
        with f.open(newline="", encoding="utf-8") as fh:
            out.extend(_open_cell_row(r, sha, rel) for r in csv.DictReader(fh))
    return out


def registry_rows(root: Path = ROOT) -> list[Row]:
    path = root / REGISTRY
    sha = _sha(path)
    latest: dict[str, dict] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["ticker"] not in latest or r["date"] >= latest[r["ticker"]]["date"]:
                latest[r["ticker"]] = r
    out = []
    for t, r in sorted(latest.items()):
        if r["verdict"] != "FAIL":
            continue
        errors = int(r["errors"] or 0)
        out.append(
            Row(
                idempotency_key=f"SAMPLE_FAIL|{t}|{r['coverage_sha256']}|{UNRECORDED_JUDGE}",
                kind="SAMPLE_FAIL",
                cell_key=f"{t}:{r['coverage_sha256']}:{UNRECORDED_JUDGE}",
                root_cause_family="sampled_errors" if errors else "bound_above_1.5pct",
                owner_lane="verifier",
                ticker=t,
                detail=f"{r['date']} n={r['n']} errors={errors} upper_bound_95={_dec(r['upper_bound_95'])}",
                source_sha=r["coverage_sha256"],
                source_path=REGISTRY,
                evidence_locator=f"{REGISTRY}: {t} {r['date']} seed {r['seed']}",
                judge_version=UNRECORDED_JUDGE,
            )
        )
    return out


_SCOPE = re.compile(r"^- withdrawal scope: `(cells|company|none)`$", re.MULTILINE)
_REASON = re.compile(r"^- withdrawal reason: `([a-z_]+)`", re.MULTILINE)
_CELL = re.compile(
    r"^- withdraw cell: `([a-z0-9_]+)\|(\d{4}-\d{2}-\d{2})\|([A-Z]+)`$", re.MULTILINE
)


def certified_sha(path: Path, text: str) -> str:
    hit = _CERTIFIED_SHA.search(text)
    if hit is None:
        raise ValueError(f"{path}: no certified coverage sha256 line")
    return hit[1]


def parse_withdrawal(text: str) -> tuple[str, str, list[tuple[str, str, str]]] | None:
    """(scope, reason, cells) of a regression file; None for one written before per-cell withdrawal (whole company)."""
    scope = _SCOPE.search(text)
    if scope is None:
        return None
    reason, cells = _REASON.search(text), _CELL.findall(text)
    if reason is None or (scope[1] == "cells") != bool(cells):
        raise ValueError(f"regression file: scope {scope[1]} with {len(cells)} cells")
    return scope[1], reason[1], cells


def regression_rows(root: Path = ROOT) -> list[Row]:
    """One CERT_WITHDRAWAL row per ticker whose weekly re-check regression still stands: the registry's latest row is a
    PASS on the certified sha the file names, dated no later than the file. A new verdict or a new certificate ends it.
    A certificate withdrawn whole before per-cell withdrawal (a file of this sha with no scope line) keeps that row:
    it is not restored and gets no second one."""
    latest_file: dict[str, tuple[str, Path]] = {}
    legacy: dict[tuple[str, str], Path] = {}
    for f in sorted((root / REGRESSIONS).glob("*.md")):
        m = _REGRESSION_FILE.fullmatch(f.name)
        if m:
            latest_file[m[1]] = (m[2], f)  # sorted by name: the later date wins
            text = f.read_text(encoding="utf-8")
            if parse_withdrawal(text) is None:
                legacy[(m[1], certified_sha(f, text))] = f
    if not latest_file:
        return []
    registry = registry_check.latest_registry(
        registry_check.read_registry(root / REGISTRY)
    )
    out = []
    for t, (day, f) in sorted(latest_file.items()):
        text = f.read_text(encoding="utf-8")
        sha = certified_sha(f, text)
        plan = parse_withdrawal(text)
        reg = registry.get(t)
        if (
            reg is None
            or reg["verdict"].strip().upper() != "PASS"
            or reg["coverage_sha256"].strip() != sha
            or day < reg["date"]
        ):
            continue
        reason, affected = "RECHECK_REGRESSION", 1
        done = "the whole certificate withdrawn"
        if (t, sha) in legacy:
            f = legacy[(t, sha)]
        elif plan is not None:
            scope, reason, cells = plan
            if scope == "cells":
                affected, done = len(cells), f"{len(cells)} cell(s) withdrawn"
            elif scope == "none":
                affected = len(registry_check.UNCOVERED_CELL.findall(text))
                done = f"{affected} shown cell(s) without a certificate, none withdrawn"
        rel = f"{REGRESSIONS}/{f.name}"
        out.append(
            Row(
                idempotency_key=f"CERT_WITHDRAWAL|{t}|{reason}|{sha}",
                kind="CENSUS_FAIL",
                cell_key=f"{t}|{reason}",
                root_cause_family=f"cert_withdrawal:{reason}",
                cells_affected=affected,
                owner_lane="approver",
                ticker=t,
                detail=f"weekly certified re-check {day}: {reason}, {done}",
                source_sha=sha,
                source_path=rel,
                evidence_locator=rel,
                judge_version=RECHECK_JUDGE,
            )
        )
    return out


def read_rows(root: Path = ROOT) -> list[Row]:
    out = []
    for f in sorted(glob.glob(str(root / READS / "*.csv"))):
        name = Path(f).name
        m = re.match(r"([A-Z.]+)-([0-9a-f]{12})\.csv$", name)
        if not m:
            continue
        t, sha12 = m.groups()
        with open(f, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                v = (r.get("verdict") or "").upper()
                if v == "MATCH":
                    continue
                needs = v in ("NEEDS_READ", "REVIEW")
                kind = "NEEDS_READ" if needs else "SAMPLE_FAIL"
                cell = f"{r['data_point']}|{r['fiscal_year']}"
                out.append(
                    Row(
                        idempotency_key=f"{kind}|{t}|{sha12}|{UNRECORDED_JUDGE}|{cell}",
                        kind=kind,
                        cell_key=f"{t}:{sha12}:{UNRECORDED_JUDGE}:{cell}",
                        root_cause_family="read_" + (v.lower() or "unverdicted"),
                        owner_lane="approver" if needs else "verifier",
                        ticker=t,
                        data_point=r["data_point"],
                        detail=f"verdict={v}",
                        source_sha=sha12,  # the certificate's coverage-sha prefix, from the file name
                        source_path=f"{READS}/{name}",
                        evidence_locator=(r.get("evidence") or "")[:300]
                        or f"{READS}/{name}",
                        judge_version=UNRECORDED_JUDGE,
                    )
                )
    return out


def drill_rows(root: Path = ROOT) -> list[Row]:
    status = {}
    with (root / STATUS).open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            status[r["rule_id"]] = r["status"].strip().split(" ")[0].lower()
    path = root / DRILL
    sha = _sha(path)
    out = []
    with path.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if status.get(r["rule_id"]) != "open" or r["kind"] != "proposal_open":
                continue
            note = r["note"]
            n = re.search(r"cells=(\d+)", note)
            el = re.search(r"element=(\S+)", note)
            out.append(
                Row(
                    idempotency_key=f"DRILL_MISS|{r['rule_id']}",
                    kind="DRILL_MISS",
                    cell_key=r["rule_id"],
                    root_cause_family=f"{note.split(' ', 1)[0]}:{el.group(1) if el else r['data_point']}",
                    owner_lane="tag_expert",
                    data_point=r["data_point"],
                    cells_affected=max(int(n.group(1)) if n else 1, 1),
                    detail=note[:400],
                    source_sha=sha,
                    source_path=DRILL,
                    evidence_locator=r["evidence"] or None,
                )
            )
    return out


def failure_rows(root: Path = ROOT) -> list[Row]:
    out = []
    for f in sorted(glob.glob(str(root / FAILURES / "*.md"))):
        text = Path(f).read_text(encoding="utf-8")
        name = Path(f).name
        reasons = [ln[2:].strip() for ln in text.splitlines() if ln.startswith("- ")]
        n = re.search(r"values that would change: (\d+)", text)
        scope = re.search(r"^Scope: (.+)$", text, re.M)
        out.append(
            Row(
                idempotency_key=f"DEAD_LETTER|refresh|{name}",
                kind="DEAD_LETTER",
                cell_key=f"refresh:{name}",
                root_cause_family="refresh_refused:"
                + (reasons[0] if reasons else "no_reason_listed")[:80],
                owner_lane="data_engineer",
                ticker=(scope.group(1).split(",")[0].strip() if scope else None)
                or "resolver-refresh",
                cells_affected=max(int(n.group(1)) if n else 1, 1),
                detail="; ".join(reasons)[:400],
                source_sha=hashlib.sha256(text.encode()).hexdigest(),
                source_path=f"{FAILURES}/{name}",
                evidence_locator=f"{FAILURES}/{name}",
            )
        )
    return out


def refused_rows(root: Path = ROOT) -> list[Row]:
    """Companies the resolver drain gave up on (refused MAX_REFUSALS times under the current rules release)."""
    out = []
    for t, e in sorted(refusals.entries(root).items()):
        if e["attempts"] < refusals.MAX_REFUSALS:
            continue
        out.append(
            Row(
                idempotency_key=f"{REFUSED_PREFIX}{t}|.{e['rules']}",
                kind="DEAD_LETTER",
                cell_key=f"refresh:{t}",
                root_cause_family="refresh_refused:exhausted",
                owner_lane="data_engineer",
                ticker=t,
                detail=f"refused {e['attempts']} times (CI run {e['run_id']}): {e['reason']}"[
                    :400
                ],
                source_path=refusals.LEDGER,
                evidence_locator=refusals.LEDGER,
            )
        )
    return out


def close_refused(conn, root: Path, rows: list[Row]) -> int:
    """_close_refused in its own transaction."""
    with _transaction(conn):
        return _close_refused(conn, root, rows)


def _close_refused(conn, root: Path, rows: list[Row]) -> int:
    """Close the drain's rows the ledger no longer lists (the company passed the gate, or a new rules release retries it).
    Without the ledger file nothing is closed."""
    if not (root / refusals.LEDGER).is_file():
        return 0
    keep = [
        r.idempotency_key for r in rows if r.idempotency_key.startswith(REFUSED_PREFIX)
    ]
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "update ops.exception_queue set closed_at = now(), closed_by = 'exception_queue.sync', close_rule_id = %s, "
            "close_test_path = %s where closed_at is null and kind = 'DEAD_LETTER' "
            "and starts_with(idempotency_key, %s) and idempotency_key <> all(%s)",
            (SYNC_CLOSE_RULE, SYNC_CLOSE_TEST, REFUSED_PREFIX, keep),
        )
        n = cur.rowcount
    return n


def extra_rows(path: Path) -> list[Row]:
    """Rows from a CSV with the Row column names (CENSUS_FAIL, orchestrator DEAD_LETTER). Strict: a bad row raises."""
    out = []
    with path.open(newline="", encoding="utf-8") as fh:
        for i, r in enumerate(csv.DictReader(fh), 2):
            kw: dict = {k: _blank(r.get(k)) for k in COLUMNS}
            for k in (
                "idempotency_key",
                "kind",
                "cell_key",
                "root_cause_family",
                "owner_lane",
            ):
                if not kw[k]:
                    raise ValueError(f"{path}:{i}: {k} is required")
            if kw["kind"] not in KINDS or kw["owner_lane"] not in LANES:
                raise ValueError(f"{path}:{i}: bad kind or owner_lane")
            kw["company_id"] = int(kw["company_id"]) if kw["company_id"] else None
            kw["cells_affected"] = int(kw["cells_affected"] or 1)
            out.append(Row(**kw))
    return out


# cell_proof names most cells `<dp>_resolved` (model.base_name); cell_display_state uses the base name. Normalize in SQL the way
# base_name does, then take the latest proof per (company, base data point, grain, period): a base row and a _resolved row of one
# cell are one cell (Ritwik, 2026-11-30: 120 of 159 template DISAGREE cells were missing from the exact-name join).
BASE_NAME_SQL = base_name_sql("data_point_name")
# Quarter cells (display-state grain Q since 0144, and the balance-sheet instants at a quarter end, grain I) are not
# certified work: they land OPEN while their proofs are still arriving (271 `quarter_instant_never_derived` total_debt cells at
# BA, PFE, JNJ, MRK 2026-12-25). A queue row, and so a certificate or a re-check, never rests on a quarter cell; it is judged
# when the quarter grain is shown and PROVEN. A quarter-end instant is a grain I row whose period end is no fiscal year end of
# the company (the year-end balance sheet is also a grain FY row of the same period end). FY and year-end I rows are unchanged.
NOT_QUARTER_CELL_SQL = """ds.grain <> 'Q' and not (ds.grain = 'I' and not exists (
        select 1 from analytics.cell_display_state fy
        where fy.company_id = ds.company_id and fy.grain = 'FY' and fy.period_end = ds.period_end))"""
# analytics.cell_proof holds millions of rows (6M on 2026-12-25): a latest-per-cell DISTINCT ON over all of it was cancelled by the
# pooler at 2 minutes and the queue stopped syncing. Both proof reads therefore run per batch of companies (COMPANY_BATCH, on
# the company_id indexes), so every statement is bounded however many companies there are. The DISAGREE read starts from the
# cells that have any DISAGREE row (verdict index) and are template cells, then confirms each one's latest row.
COMPANY_BATCH = 25
# wall-clock cap of ONE such read over all companies: the sync also runs inside the orchestrator's plan job (90 min), so a
# loaded database must fail the sync loudly rather than hold the plan until the job is killed
READ_BUDGET_S = 1200
# wall-clock cap of one whole sync (file reads, live reads, upsert): below the 45 minutes of the jobs that run it. An overrun
# never moves the watermark, so the next run reads the same companies again (the upsert is idempotent; on the orchestrator's
# autocommit connection too nothing is written).
SYNC_BUDGET_S = 2400
# incremental sync: at most this many changed companies per run, oldest change first, so every run finishes and the next one
# takes the rest (about 1 s of server time per large company on a loaded database)
MAX_CHANGED = 500
# full pass: companies per committed slice, tries per slice (a loaded database cancels or deadlocks a statement now and then),
# and the wall clock after which no new slice starts (below the job's 355 minutes)
FULL_SLICE = 100
FULL_TRIES = 3
FULL_BUDGET_S = 5 * 3600
# the watermark trails the run's start: a display writer's updated_at is its transaction start, and it may commit later
WATERMARK_OVERLAP = timedelta(minutes=15)
FIRST_LOOKBACK = timedelta(hours=24)  # no watermark yet (before the first run)
WATERMARK_SOURCE = "exception_queue.watermark"
WATERMARK_KEY = "exception_queue_watermark"
# a company changed when its display rows were rewritten, or when the proof writer recorded a new or removed proof (a proof
# alone can change a row's class, family and value). The display read has no updated_at index and one statement over the whole
# table passed 115 s on a cold cache, so it reads CHANGED_PAGES heap pages at a time (TID range scans, sequential reads).
CHANGED_PAGES = 10_000  # 80 MB
CHANGED_SQL = """
select company_id, max(updated_at) from analytics.cell_display_state
where ctid >= %s::tid and ctid < %s::tid and updated_at > %s group by 1
"""
PROVED_SQL = f"""
select (versions->>'{PROOF_EVENT_KEY}')::bigint, max(occurred_at) from ops.pipeline_event
where source = '{PROOF_EVENT_SOURCE}' and occurred_at > %s group by 1
"""
_PROOF_DP_SQL = base_name_sql("p.data_point_name")
LIVE_DISAGREE_SQL = f"""
with disagreed as materialized (
    select distinct p.company_id, {_PROOF_DP_SQL} as dp, p.period_grain, p.period_end
    from analytics.cell_proof p
    where p.company_id = any(%s::bigint[]) and p.verdict = 'DISAGREE'
), template as materialized (
    select d.company_id, d.dp, d.period_grain, d.period_end, ds.display
    from disagreed d
    join analytics.cell_display_state ds
      on ds.company_id = d.company_id and ds.data_point = d.dp and ds.grain = d.period_grain
     and ds.period_end = d.period_end
    where {NOT_QUARTER_CELL_SQL}
)
select t.company_id, c.primary_ticker, c.cik, t.dp, t.period_grain, t.period_end::text, t.display,
       l.reason_code, l.shown_value, l.shown_accession
from template t
join core.company c on c.id = t.company_id
cross join lateral (
    select p.verdict, p.reason_code, p.shown_value, p.shown_accession from analytics.cell_proof p
    where p.company_id = t.company_id
      and p.data_point_name in (t.dp, t.dp || '_resolved', t.dp || '_sanity_resolved')
      and {_PROOF_DP_SQL} = t.dp
      and p.period_grain = t.period_grain and p.period_end = t.period_end
    order by p.proved_at desc, p.id desc limit 1
) l
where l.verdict = 'DISAGREE'
order by t.company_id, t.dp, t.period_end
"""


class SyncBudgetExceeded(TimeoutError):
    pass


def check_budget(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise SyncBudgetExceeded(
            f"exception queue sync passed its {SYNC_BUDGET_S}s wall-clock budget: nothing was synced"
        )


def _per_company_batch(
    cur,
    sql: str,
    company_ids: Sequence[int] | None = None,
    deadline: float | None = None,
    params=lambda batch: (batch,),
    size: int | None = None,
) -> list[tuple]:
    """Run `sql` (one `%s` = a bigint[] of company ids, or what `params` builds from a batch) over every core.company in id
    order (or `company_ids`), COMPANY_BATCH at a time."""
    if company_ids is None:
        cur.execute("select id from core.company order by id")
        company_ids = [r[0] for r in cur.fetchall()]
    ids = sorted(company_ids)
    step = size or COMPANY_BATCH
    got: list[tuple] = []
    t0 = time.monotonic()
    for i in range(0, len(ids), step):
        if time.monotonic() - t0 > READ_BUDGET_S:
            raise TimeoutError(
                f"queue read exceeded {READ_BUDGET_S}s after {i} of {len(ids)} companies: nothing was synced"
            )
        check_budget(deadline)
        cur.execute(sql, params(ids[i : i + step]))
        got += cur.fetchall()
    return got


LIVE_SOURCE = "analytics.cell_proof (latest per cell) x analytics.cell_display_state"


def live_disagree_rows(
    conn, company_ids: Sequence[int] | None = None, deadline: float | None = None
) -> list[Row] | None:
    """Template cells (a cell_display_state row exists, whatever its display state: SHOWN_VALUE, OPEN, HIDDEN_ROW,
    HIDDEN_YEAR) whose LATEST cell_proof verdict is DISAGREE, read from the live database. A file lists only display = OPEN
    cells, so a cell proved DISAGREE after it was written (or hidden) never reached the queue (M1 gate re-review 2026-11-29: 24
    such cells). None when the proof tables do not exist (a queue-only database)."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "select to_regclass('analytics.cell_proof') is not null and to_regclass('analytics.cell_display_state') is not null"
        )
        if not cur.fetchone()[0]:
            return None
        got = _per_company_batch(
            cur, LIVE_DISAGREE_SQL, company_ids, deadline
        )  # no rollback: the caller's open transaction is not ours to end
    out = []
    for cid, tick, cik, dp, grain, pend, display, code, val, acc in got:
        v = _dec(str(val)) if val is not None else None
        out.append(
            Row(
                idempotency_key=f"DISAGREE|{cid}|{dp}|{grain}|{pend}",
                kind="DISAGREE",
                cell_key=f"{dp}|{grain}|{pend}",
                root_cause_family=code or "no_reason_code",
                owner_lane="proof",  # PIPELINE.md section 8: DISAGREE is worked by the proof lane, then the resolver
                ticker=tick,
                cik=cik,
                company_id=int(cid),
                data_point=dp,
                period_end=pend,
                detail=f"latest cell_proof DISAGREE; display={display}"
                + (f" shown_value={v}" if v else ""),
                source_path=LIVE_SOURCE,
                evidence_locator=acc,
            )
        )
    return out


RESTATED_SQL = """
select distinct c.company_id, co.primary_ticker, co.cik, c.data_point, c.grain, c.period_end::text, c.fiscal_year,
       c.accession, c.shown_value, c.certificate_path
from analytics.display_cell_certificate c join core.company co on co.id = c.company_id
where c.invalidated_reason = 'restated' and c.display = 'SHOWN_VALUE'
order by 1, 4, 6
"""
RESTATED_FAMILY = "RESTATED:face_column"


def live_restated_rows(conn, root: Path = ROOT, source=None) -> list[Row] | None:
    """Certified cells stamped 'restated' whose CORRECTED rule (display_cert.restate_findings: the latest face-column filing rebuilds
    the cell) still FAILS: the resolver must serve the latest face-column value (MO operating_expenses FY2016-18, BA
    comprehensive_income FY2016-17: ASC 606 retrospective and pension reclassifications). Stamps from the older any-later-print rule
    are filtered out by the new rule, so no work item is opened for a cell that is in fact right. Signs come from the certificate
    file. None when the certificate table is absent."""
    from scrooner_pipeline.certification import display_cert as dc

    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "select to_regclass('analytics.display_cell_certificate') is not null"
        )
        if not cur.fetchone()[0]:
            return None
        cur.execute(RESTATED_SQL)
        got = cur.fetchall()
    import json

    src = source if source is not None else dc.SqlFactSource(conn)
    out, cache = [], {}
    for cid, tick, cik, dp, grain, pe, fy, acc, val, path in got:
        f = root / path
        if path not in cache:
            cache[path] = json.loads(f.read_text()) if f.exists() else None
        doc = cache[path]
        cell = next(
            (
                x
                for x in (doc or {}).get("cells", ())
                if x["data_point"] == dp
                and x["period_end"] == pe
                and x["accession"] == acc
            ),
            None,
        )
        if cell is None:
            continue
        parts = cell.get("parts") or [{"tag": cell.get("tag"), "dims": "", "sign": 1}]
        if any(p.get("qtrs") for p in parts):
            continue  # a derived quarter's inputs are not same-period facts (display_cert_load._restate_keys)
        keys = list(
            dict.fromkeys(
                (p["tag"], p.get("dims") or "", int(p.get("sign", 1))) for p in parts
            )
        )
        found = [
            x
            for x in dc.restate_findings(
                [
                    (
                        dp,
                        str(fy),
                        pe,
                        {"I": 0, "Q": 1}.get(grain, 4),
                        acc,
                        keys,
                        Decimal(val),
                    )
                ],
                src,
            )
            if x.severity == "FAIL"
        ]
        if not found:
            continue
        out.append(
            Row(
                idempotency_key=f"OPEN|{cid}|{dp}|{grain}|{pe}|restated",
                kind="OPEN",
                cell_key=f"{dp}|{grain}|{pe}",
                root_cause_family=RESTATED_FAMILY,
                owner_lane="resolver",
                ticker=tick,
                cik=cik,
                company_id=int(cid),
                data_point=dp,
                period_end=pe,
                detail=found[0].detail[:400],
                source_path=path,
                evidence_locator=acc,
            )
        )
    return out


LIVE_NOT_OPEN_SQL = """
select company_id, data_point, period_end::text
from analytics.cell_display_state
where company_id = any(%s::bigint[])
group by 1, 2, 3
having not bool_or(display = 'OPEN')
"""


# materialized: the batch's rows are read once through the company index and hash-joined to the keys (one index probe per key
# was still on its first batches after 12 minutes live, 2026-12-25)
LIVE_NOT_OPEN_KEYS_SQL = """
with d as materialized (
    select company_id, data_point, period_end, display from analytics.cell_display_state
    where company_id = any(%(ids)s::bigint[])
)
select company_id, data_point, period_end::text
from d
join unnest(%(cid)s::bigint[], %(dp)s::text[], %(pe)s::date[]) k(company_id, data_point, period_end)
  using (company_id, data_point, period_end)
group by 1, 2, 3
having not bool_or(display = 'OPEN')
"""


def live_not_open_cells(
    conn,
    company_ids: Sequence[int] | None = None,
    deadline: float | None = None,
    listed: set[tuple[int, str, str]] | None = None,
) -> set[tuple[int, str, str]] | None:
    """Cells whose LIVE display state (analytics.cell_display_state, every grain of the period) is no longer OPEN: shown,
    hidden row or hidden year. A file's OPEN rows go stale: a
    cell that is now SHOWN_VALUE or hidden with evidence kept an open queue row and the gate counted it (2026-11-30: 243 of 490
    structural_not_presented rows were SHOWN_VALUE live). None when the state table does not exist (a queue-only database)."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute("select to_regclass('analytics.cell_display_state') is not null")
        if not cur.fetchone()[0]:
            return None
        if listed is None:
            got = _per_company_batch(cur, LIVE_NOT_OPEN_SQL, company_ids, deadline)
        else:
            # only the cells the files list are asked about: the whole not-open state (2M+ rows) is never sent to the client
            by_company: dict[int, list[tuple[str, str]]] = defaultdict(list)
            for cid, dp, pe in listed:
                by_company[cid].append((dp, pe))

            def keys(batch: list[int]) -> dict:
                k = [(c, dp, pe) for c in batch for dp, pe in by_company[c]]
                return {
                    "ids": batch,
                    "cid": [x[0] for x in k],
                    "dp": [x[1] for x in k],
                    "pe": [x[2] for x in k],
                }

            wanted = set(by_company) if company_ids is None else set(company_ids)
            got = _per_company_batch(
                cur,
                LIVE_NOT_OPEN_KEYS_SQL,
                sorted(wanted & set(by_company)),
                deadline,
                keys,
            )
    return {(int(c), dp, pe) for c, dp, pe in got}


def drop_stale_open(
    rows: list[Row], not_open: set[tuple[int, str, str]] | None
) -> list[Row]:
    """Remove file-built OPEN rows whose cell is live non-OPEN. A cell with no live state row is kept (unknown is not closed)."""
    if not not_open:
        return rows
    return [
        r
        for r in rows
        if not (
            r.kind == "OPEN"
            and (r.source_path or "").startswith(OPEN_SHOWN)
            and (r.company_id, r.data_point, r.period_end) in not_open
        )
    ]


LIVE_OPEN_SQL = f"""
select ds.company_id, c.primary_ticker, c.cik, ds.data_point, ds.grain, ds.period_end::text,
       l.verdict, l.reason_code, l.shown_accession
from analytics.cell_display_state ds
join core.company c on c.id = ds.company_id
left join lateral (
    select p.verdict, p.reason_code, p.shown_accession from analytics.cell_proof p
    where p.company_id = ds.company_id and p.data_point_name in (ds.data_point, ds.data_point || '_resolved')
      and p.period_grain = ds.grain and p.period_end = ds.period_end
    order by p.proved_at desc, p.id desc limit 1
) l on true
where ds.company_id = any(%s::bigint[]) and ds.display = 'OPEN' and {NOT_QUARTER_CELL_SQL}
order by ds.company_id, ds.data_point, ds.period_end
"""


def live_open_rows(
    conn, company_ids: Sequence[int] | None = None, deadline: float | None = None
) -> list[Row] | None:
    """The queue's primary OPEN source: every template cell the LIVE display state says is OPEN (analytics.cell_display_state),
    with the family from its latest cell_proof verdict and reason. The open-shown files only enrich (build keeps the file's
    richer resolver family where the file lists the same cell). A cell whose latest proof is
    DISAGREE is the DISAGREE kind's (live_disagree_rows), never queued twice. None without the state/proof tables."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "select to_regclass('analytics.cell_proof') is not null and to_regclass('analytics.cell_display_state') is not null"
            " and to_regclass('core.company') is not null"
        )
        if not cur.fetchone()[0]:
            return None
        got = _per_company_batch(cur, LIVE_OPEN_SQL, company_ids, deadline)
    out = []
    for cid, tick, cik, dp, grain, pend, verdict, code, acc in got:
        if verdict == "DISAGREE":
            continue
        family = f"LIVE:{verdict or 'no_proof_row'}" + (f":{code}" if code else "")
        out.append(
            Row(
                idempotency_key=f"OPEN|{cid}|{dp}|{grain}|{pend}",
                kind="OPEN",
                cell_key=f"{dp}|{grain}|{pend}",
                root_cause_family=family,
                owner_lane="resolver",
                ticker=tick,
                cik=cik,
                company_id=int(cid),
                data_point=dp,
                period_end=pend,
                detail=f"live display OPEN; latest proof={verdict or 'none'}",
                source_path=LIVE_SOURCE,
                evidence_locator=acc,
            )
        )
    return out


def build(
    root: Path = ROOT,
    extra: Sequence[Path] = (),
    conn=None,
    restate_source=None,
    company_ids: Sequence[int] | None = None,
    deadline: float | None = None,
    cells_only: bool = False,
) -> list[Row]:
    """`company_ids` scopes the cell rows (open-shown files and live reads) to those companies; every other kind is whole.
    `cells_only` (a slice of a full pass, needs `company_ids`): only the OPEN and DISAGREE rows of those companies."""
    tickers = None
    if company_ids is not None and conn is not None:
        with conn.cursor() as cur:
            cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
            cur.execute(
                "select primary_ticker from core.company where id = any(%s)",
                (list(company_ids),),
            )
            tickers = {r[0] for r in cur.fetchall()}
    files = coverage_rows(root, tickers)
    if company_ids is not None:
        scope = set(company_ids)
        files = [r for r in files if r.company_id in scope]
    rows = (
        files
        if cells_only
        else files
        + registry_rows(root)
        + regression_rows(root)
        + read_rows(root)
        + drill_rows(root)
        + failure_rows(root)
        + refused_rows(root)
    )
    if conn is not None:
        listed = {
            (r.company_id, r.data_point, r.period_end)
            for r in rows
            if r.kind == "OPEN" and r.company_id and r.data_point and r.period_end
        }
        rows = drop_stale_open(
            rows, live_not_open_cells(conn, company_ids, deadline, listed)
        )
        have = {
            (r.company_id, r.data_point, r.period_end) for r in rows if r.kind == "OPEN"
        }
        rows += [
            r
            for r in live_open_rows(conn, company_ids, deadline) or []
            if (r.company_id, r.data_point, r.period_end) not in have
        ]  # the file's richer family wins where it lists the same cell
        have = {
            (r.company_id, r.data_point, r.period_end)
            for r in rows
            if r.kind in ("OPEN", "DISAGREE")
        }
        rows += [
            r
            for r in live_disagree_rows(conn, company_ids, deadline) or []
            if (r.company_id, r.data_point, r.period_end) not in have
        ]  # the file's row wins when it lists the cell
        have = {
            (r.company_id, r.data_point, r.period_end)
            for r in rows
            if r.kind in ("OPEN", "DISAGREE")
        }
        rows += [
            r
            for r in live_restated_rows(conn, root, restate_source) or []
            if (r.company_id, r.data_point, r.period_end) not in have
        ]
    for p in extra:
        rows += extra_rows(p)
    if cells_only:
        scope = set(company_ids or ())
        rows = [
            r for r in rows if r.kind in ("OPEN", "DISAGREE") and r.company_id in scope
        ]
    return list(
        {r.idempotency_key: r for r in rows}.values()
    )  # one row per key within a batch


def counts(rows) -> dict[tuple[str, str], tuple[int, int]]:
    """(kind, family) -> (items, cells affected)."""
    c: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        c[(r.kind, r.root_cause_family)][0] += 1
        c[(r.kind, r.root_cause_family)][1] += r.cells_affected
    return {k: (v[0], v[1]) for k, v in c.items()}


def format_counts(rows) -> str:
    by_kind = Counter(r.kind for r in rows)
    lines = [f"rows: {len(rows)}"] + [
        f"kind {k}: {by_kind[k]}" for k in KINDS if by_kind[k]
    ]
    lines.append("kind | root_cause_family | items | cells_affected")
    for (k, f), (n, cells) in sorted(
        counts(rows).items(),
        key=lambda kv: (KINDS.index(kv[0][0]), -kv[1][1], kv[0][1]),
    ):
        lines.append(f"{k} | {f} | {n} | {cells}")
    return "\n".join(lines)


_CELL_KIND = "ops.exception_queue.kind in ('OPEN', 'DISAGREE')"
UPSERT = f"""
insert into ops.exception_queue (idempotency_key, kind, cell_key, root_cause_family, owner_lane, ticker, cik, company_id,
    data_point, period_end, cells_affected, detail, source_sha, source_path, evidence_locator, judge_version)
values (%(idempotency_key)s, %(kind)s, %(cell_key)s, %(root_cause_family)s, %(owner_lane)s, %(ticker)s, %(cik)s,
    %(company_id)s, %(data_point)s, %(period_end)s, %(cells_affected)s, %(detail)s, %(source_sha)s, %(source_path)s,
    %(evidence_locator)s, %(judge_version)s)
on conflict (idempotency_key) do update set
    root_cause_family = excluded.root_cause_family, cells_affected = excluded.cells_affected, detail = excluded.detail,
    source_sha = excluded.source_sha, source_path = excluded.source_path, evidence_locator = excluded.evidence_locator,
    last_seen_at = now(),
    -- a cell still OPEN/DISAGREE after a close means the close did not work: reopen. Other kinds stay closed.
    reopened_count = ops.exception_queue.reopened_count
        + case when ops.exception_queue.closed_at is not null and {_CELL_KIND} then 1 else 0 end,
    opened_at = case when ops.exception_queue.closed_at is not null and {_CELL_KIND}
                     then now() else ops.exception_queue.opened_at end,
    closed_at = case when {_CELL_KIND} then null else ops.exception_queue.closed_at end,
    close_rule_id = case when {_CELL_KIND} then null else ops.exception_queue.close_rule_id end,
    close_test_path = case when {_CELL_KIND} then null else ops.exception_queue.close_test_path end,
    close_hide_class = case when {_CELL_KIND} then null else ops.exception_queue.close_hide_class end,
    close_evidence = case when {_CELL_KIND} then null else ops.exception_queue.close_evidence end,
    closed_by = case when {_CELL_KIND} then null else ops.exception_queue.closed_by end
"""


def _params(r: Row) -> dict:
    return {k: getattr(r, k) for k in COLUMNS}


@contextmanager
def _transaction(conn, *, rollback: bool = False):
    """One explicit transaction on either kind of connection. On an autocommit connection (the orchestrator's) there is none
    otherwise: SET LOCAL is a no-op there and every statement commits by itself. A non-autocommit connection is committed
    (or rolled back) at the end, as these functions always did."""
    with conn.transaction(force_rollback=rollback):
        yield
    if not conn.autocommit:
        conn.rollback() if rollback else conn.commit()


def load(
    conn, rows: list[Row], apply: bool, deadline: float | None = None
) -> dict[str, int]:
    """Upsert rows in chunks inside one transaction. Dry run: count new vs existing, roll back, write nothing."""
    with _transaction(conn, rollback=not apply):
        return _load(conn, rows, apply, deadline)


def _load(conn, rows: list[Row], apply: bool, deadline: float | None) -> dict[str, int]:
    keys = [r.idempotency_key for r in rows]
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "select count(*) from ops.exception_queue where idempotency_key = any(%s)",
            (keys,),
        )
        existing = cur.fetchone()[0]
        if apply:
            for i in range(0, len(rows), CHUNK):
                check_budget(deadline)
                cur.executemany(UPSERT, [_params(r) for r in rows[i : i + CHUNK]])
    return {"rows": len(rows), "new": len(rows) - existing, "existing": existing}


# kinds built from files in the repo: a row of these kinds whose key is no longer in the source is closed by the sync.
# DEAD_LETTER (the orchestrator owns it) and CENSUS_FAIL (arrives through --extra-csv) are never closed by it.
SYNCED_KINDS = ("OPEN", "DISAGREE", "SAMPLE_FAIL", "NEEDS_READ", "DRILL_MISS")
SYNC_CLOSE_RULE = "source_closed"
SYNC_CLOSE_TEST = "pipeline/tests/unit/test_exception_queue.py"


def sync_closed(
    conn, rows: list[Row], company_ids: Sequence[int] | None = None
) -> dict[str, int]:
    """_sync_closed in its own transaction."""
    with _transaction(conn):
        return _sync_closed(conn, rows, company_ids)


def _sync_closed(
    conn, rows: list[Row], company_ids: Sequence[int] | None = None
) -> dict[str, int]:
    """Close open rows of the file-built kinds whose key the current sources no longer list (a drill proposal closed in
    STATUS.csv, a cell now PROVEN, a registry verdict superseded). Fails CLOSED per kind: when the sources produced no row of a
    kind at all while the table holds open rows of it, that kind is skipped (a missing or unreadable file must never mass-close
    the queue). Returns {kind: closed} for the kinds it closed (skipped kinds: {kind: -1}).

    `company_ids` (an incremental run): OPEN and DISAGREE close only rows of those companies, whose state was read just now,
    so no row of a kind among them means their cells are resolved."""
    present: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        present[r.kind].append(r.idempotency_key)
    out: dict[str, int] = {}
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        for kind in SYNCED_KINDS:
            if company_ids is not None and kind in ("OPEN", "DISAGREE"):
                cur.execute(
                    "update ops.exception_queue set closed_at = now(), closed_by = 'exception_queue.sync', "
                    "close_rule_id = %s, close_test_path = %s where kind = %s and closed_at is null "
                    "and company_id = any(%s::bigint[]) and idempotency_key <> all(%s::text[])",
                    (
                        SYNC_CLOSE_RULE,
                        SYNC_CLOSE_TEST,
                        kind,
                        list(company_ids),
                        present[kind],
                    ),
                )
                out[kind] = cur.rowcount
                continue
            cur.execute(
                "select count(*) from ops.exception_queue where kind = %s and closed_at is null",
                (kind,),
            )
            open_n = cur.fetchone()[0]
            if not open_n:
                continue
            if not present[kind]:
                out[kind] = -1
                continue
            cur.execute(
                "update ops.exception_queue set closed_at = now(), closed_by = 'exception_queue.sync', close_rule_id = %s, "
                "close_test_path = %s where kind = %s and closed_at is null and idempotency_key <> all(%s)",
                (SYNC_CLOSE_RULE, SYNC_CLOSE_TEST, kind, present[kind]),
            )
            out[kind] = cur.rowcount
    return out


def read_watermark(conn) -> tuple[datetime, datetime | None] | None:
    """(the run's start by the database clock, the stored watermark). None when the state the incremental sync needs is not
    there (a queue-only database): the caller then reads everything."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "select to_regclass('ops.pipeline_event') is not null and to_regclass('analytics.cell_proof') is not null "
            "and to_regclass('analytics.cell_display_state') is not null and to_regclass('core.company') is not null "
            "and exists (select 1 from information_schema.columns where table_schema = 'analytics' "
            "and table_name = 'cell_display_state' and column_name = 'updated_at')"
        )
        if not cur.fetchone()[0]:
            return None
        cur.execute("select now()")
        start = cur.fetchone()[0]
        cur.execute(
            "select max((versions->>%s)::timestamptz) from ops.pipeline_event where source = %s",
            (WATERMARK_KEY, WATERMARK_SOURCE),
        )
        return start, cur.fetchone()[0]


def changed_companies(
    conn,
    since: datetime,
    start: datetime,
    limit: int | None = None,
    deadline: float | None = None,
) -> tuple[list[int], datetime, int]:
    """(companies to sync, the watermark to store once they are synced, how many changed). Oldest change first, at most
    `limit` (companies sharing the last change time stay together, so none is skipped)."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "select pg_relation_size('analytics.cell_display_state'::regclass) / current_setting('block_size')::int"
        )
        pages = int(cur.fetchone()[0])
        changed = []
        for first in range(0, pages + 1, CHANGED_PAGES):
            check_budget(deadline)
            end = first + CHANGED_PAGES
            # the last range is open: the table may grow while it is read
            end = end if end <= pages else 4294967294
            cur.execute(CHANGED_SQL, (f"({first},0)", f"({end},0)", since))
            changed += cur.fetchall()
        cur.execute(PROVED_SQL, (since,))
        changed += cur.fetchall()
    latest: dict[int, datetime] = {}
    for company_id, at in changed:
        latest[company_id] = max(at, latest.get(company_id, at))
    got = sorted(latest.items(), key=lambda x: (x[1], x[0]))
    limit = limit or MAX_CHANGED
    mark = start - WATERMARK_OVERLAP
    if len(got) > limit:
        cut = got[limit - 1][1]
        mark = min(mark, cut)
        return [c for c, at in got if at <= cut], mark, len(got)
    return [c for c, _ in got], mark, len(got)


def write_watermark(conn, mark: datetime) -> None:
    with _transaction(conn):
        _write_watermark(conn, mark)


def _write_watermark(conn, mark: datetime) -> None:
    """One ops.pipeline_event row, written already planned so the orchestrator's planner never takes it as an event."""
    versions = {WATERMARK_KEY: mark.isoformat()}
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "insert into ops.pipeline_event (cik, cause, versions, versions_hash, source, planned_at, plan_outcome) "
            "values ('*', 'rule_version', %s::jsonb, %s, %s, now(), 'no_companies') "
            "on conflict (cik, cause, versions_hash) do nothing",
            (json.dumps(versions), versions_hash(versions), WATERMARK_SOURCE),
        )


# --- Orphaned display state: canonical_fact rewritten, display state not rebuilt ---------------------------------------
# analytics.shown_cell fails closed on a gone fact, so such a company is BLANK on the site with no error anywhere
# (2026-12-25: 28 companies). Found by: a SHOWN_VALUE display row whose fact (id, company, value) is gone, or a company
# with SHOWN_VALUE rows and no value row in shown_cell_store. Kind DEAD_LETTER (the table's CHECK), its own key prefix;
# this code alone opens and closes it.
ORPHAN_PREFIX = "DEAD_LETTER|display_orphaned|"
ORPHAN_BATCH = 50
ORPHAN_READY_SQL = (
    "select to_regclass('analytics.shown_cell_store') is not null and to_regclass('analytics.canonical_fact') is not null "
    "and exists (select 1 from information_schema.columns where table_schema = 'analytics' "
    "and table_name = 'cell_display_state' and column_name = 'canonical_fact_id')"
)
ORPHAN_SQL = """
with s as (
    select d.company_id, count(*) as shown, count(*) filter (where f.id is null) as orphaned
    from analytics.cell_display_state d
    left join analytics.canonical_fact f
      on f.id = d.canonical_fact_id and f.company_id = d.company_id and f.value = d.value
    where d.display = 'SHOWN_VALUE' and d.company_id = any(%(ids)s)
    group by d.company_id
)
select s.company_id, s.shown, s.orphaned,
       not exists (select 1 from analytics.shown_cell_store x
                   where x.company_id = s.company_id and x.cell_state = 'value') as served_none
from s
where s.orphaned > 0 or not exists (select 1 from analytics.shown_cell_store x
                                    where x.company_id = s.company_id and x.cell_state = 'value')
order by s.company_id
"""


def orphan_sync(
    conn, company_ids: Sequence[int] | None = None, deadline: float | None = None
) -> dict:
    """Check `company_ids` (None: every company) in batches; open or reopen a queue row per blank company and close the
    rows of checked companies that are whole again. Returns {checked, companies: [ids]}. Commits."""
    with _transaction(conn), conn.cursor() as cur:
        cur.execute(ORPHAN_READY_SQL)
        if not cur.fetchone()[0]:
            return {"checked": 0, "companies": []}
        if company_ids is None:
            cur.execute("select id from core.company order by id")
            company_ids = [r[0] for r in cur.fetchall()]
    ids, found = sorted(set(company_ids)), []
    for i in range(0, len(ids), ORPHAN_BATCH):
        check_budget(deadline)
        batch = ids[i : i + ORPHAN_BATCH]
        with _transaction(conn), conn.cursor() as cur:
            cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
            cur.execute(ORPHAN_SQL, {"ids": batch})
            rows = [
                Row(
                    idempotency_key=f"{ORPHAN_PREFIX}{cid}",
                    kind="DEAD_LETTER",
                    cell_key="display_orphaned",
                    root_cause_family="display_orphaned",
                    owner_lane="data_engineer",
                    company_id=cid,
                    cells_affected=max(orphaned or shown, 1),
                    detail=f"{orphaned} of {shown} shown-value display rows point at a gone canonical_fact row"
                    + (
                        "; shown_cell has no value for the company"
                        if served_none
                        else ""
                    )
                    + "; rebuild: orchestrator.display_rebuild",
                    source_path="exception_queue.orphan_sync",
                )
                for cid, shown, orphaned, served_none in cur.fetchall()
            ]
            keys = [r.idempotency_key for r in rows]
            if rows:
                cur.executemany(UPSERT, [_params(r) for r in rows])
                # UPSERT reopens cell kinds only: a company orphaned again must not stay closed
                cur.execute(
                    "update ops.exception_queue set closed_at = null, closed_by = null, close_rule_id = null, "
                    "close_test_path = null, reopened_count = reopened_count + 1, opened_at = now() "
                    "where idempotency_key = any(%s) and closed_at is not null",
                    (keys,),
                )
            cur.execute(
                "update ops.exception_queue set closed_at = now(), closed_by = 'exception_queue.orphan_sync', "
                "close_rule_id = %s, close_test_path = %s where idempotency_key = any(%s) and closed_at is null",
                (
                    SYNC_CLOSE_RULE,
                    SYNC_CLOSE_TEST,
                    [
                        f"{ORPHAN_PREFIX}{c}"
                        for c in batch
                        if f"{ORPHAN_PREFIX}{c}" not in keys
                    ],
                ),
            )
        found += [r.company_id for r in rows]
    return {"checked": len(ids), "companies": found}


FULL_ORDER_SQL = """
select c.id from core.company c
left join (select company_id, min(last_seen_at) as seen from ops.exception_queue
           where closed_at is null and kind in ('OPEN', 'DISAGREE') group by 1) q on q.company_id = c.id
order by q.seen nulls last, c.id
"""


def _full_pass(conn, root: Path, restate_source, budget_s: float) -> dict:
    """Read, upsert and close the cell rows of every company, FULL_SLICE companies per transaction. A slice that keeps being
    cancelled or deadlocked is left as it was and reported; no new slice starts after `budget_s`. Returns
    {loaded, closed, orphans, companies, failed, remaining}."""
    import psycopg

    retryable = (
        psycopg.errors.QueryCanceled,
        psycopg.errors.DeadlockDetected,
        psycopg.errors.LockNotAvailable,
    )
    t0 = time.monotonic()
    with _transaction(conn), conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(FULL_ORDER_SQL)
        ids = [r[0] for r in cur.fetchall()]
    loaded: Counter = Counter()
    closed: Counter = Counter()
    orphans: list[int] = []
    failed: list[int] = []
    done = 0
    for i in range(0, len(ids), FULL_SLICE):
        if time.monotonic() - t0 >= budget_s:
            break
        part = ids[i : i + FULL_SLICE]
        for attempt in range(1, FULL_TRIES + 1):
            try:
                with _transaction(conn):
                    rows = build(
                        root,
                        (),
                        conn,
                        restate_source,
                        company_ids=part,
                        cells_only=True,
                    )
                    got = _load(conn, rows, True, None)
                    shut = _sync_closed(conn, rows, part)
                found = orphan_sync(conn, part)["companies"]
            except retryable as e:
                print(
                    f"full pass: slice at {i}, try {attempt} of {FULL_TRIES}: {type(e).__name__}",
                    file=sys.stderr,
                )
                if attempt == FULL_TRIES:
                    failed += part
                continue
            loaded.update(got)
            closed.update({k: shut[k] for k in ("OPEN", "DISAGREE")})
            orphans += found
            break
        done += len(part)
        print(
            f"full pass: {done} of {len(ids)} companies, {time.monotonic() - t0:.0f}s, rows {loaded['rows']}, "
            f"closed {dict(closed)}",
            file=sys.stderr,
            flush=True,
        )
    return {
        "loaded": dict(loaded),
        "closed": dict(closed),
        "orphans": {"checked": done - len(failed), "companies": orphans},
        "companies": len(ids),
        "failed": failed,
        "remaining": len(ids) - done,
    }


def sync(
    conn,
    root: Path = ROOT,
    extra: Sequence[Path] = (),
    restate_source=None,
    budget_s: float | None = SYNC_BUDGET_S,
    full: bool = False,
    on_rows=None,
) -> dict:
    """The event-driven refresh: load the sources (upsert; a reappearing cell reopens) then close what they no longer list.
    Incremental unless `full`. Explicit transactions, on an autocommit connection too: the reads (so their SET LOCAL
    timeout applies), load and close together (all or nothing), the orphan check one batch at a time, and the watermark
    last, so it moves only after everything before it has committed. `full`: the other kinds first, as one transaction, then
    the cell rows slice by slice (_full_pass); the watermark moves only when no company was left out."""
    deadline = None if budget_s is None or full else time.monotonic() + budget_s
    with _transaction(conn):
        state = read_watermark(conn)
        ids: list[int] | None = None
        mark: datetime | None = None
        scope: dict[str, object] = {"mode": "full"}
        if state is not None:
            start, since = state
            if full:
                ids, mark = (
                    [],
                    start - WATERMARK_OVERLAP,
                )  # no company here: the slices follow
            else:
                ids, mark, changed = changed_companies(
                    conn, since or start - FIRST_LOOKBACK, start, deadline=deadline
                )
                scope = {
                    "mode": "incremental",
                    "since": (since or start - FIRST_LOOKBACK).isoformat(),
                    "no_watermark": since is None,
                    "changed": changed,
                    "synced": len(ids),
                }
        rows = build(
            root, extra, conn, restate_source, company_ids=ids, deadline=deadline
        )
    if on_rows:
        on_rows(rows)
    with _transaction(conn):
        loaded = _load(conn, rows, True, deadline)
        closed = _sync_closed(conn, rows, ids)
        if n := _close_refused(conn, root, rows):
            closed["DEAD_LETTER"] = n
    # incremental: the changed companies only; the daily `orphans` command checks every company
    orphans = orphan_sync(conn, ids, deadline)
    if full and state is not None:
        cells = _full_pass(
            conn, root, restate_source, FULL_BUDGET_S if budget_s is None else budget_s
        )
        loaded = {k: n + cells["loaded"].get(k, 0) for k, n in loaded.items()}
        closed.update(cells["closed"])
        orphans = cells["orphans"]
        scope |= {k: cells[k] for k in ("companies", "failed", "remaining")}
        if cells["failed"] or cells["remaining"]:
            mark = None
    if mark is not None:
        write_watermark(conn, mark)
    return {"loaded": loaded, "closed": closed, "scope": scope, "orphans": orphans}


def close_item(
    conn,
    key: str,
    by: str,
    rule_id=None,
    test_path=None,
    hide_class=None,
    evidence=None,
) -> bool:
    """Close one open item. The table's CHECK refuses a close without (rule id + test path) or (hide class + evidence)."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute(
            "update ops.exception_queue set closed_at = now(), closed_by = %s, close_rule_id = %s, close_test_path = %s, "
            "close_hide_class = %s, close_evidence = %s where idempotency_key = %s and closed_at is null",
            (
                by,
                _blank(rule_id),
                _blank(test_path),
                _blank(hide_class),
                _blank(evidence),
                key,
            ),
        )
        n = cur.rowcount
    conn.commit()
    return n == 1


REPORT_FLOW = """
select d::date as day,
       (select count(*) from ops.exception_queue where opened_at >= d and opened_at < d + interval '1 day') as inflow,
       (select count(*) from ops.exception_queue where closed_at >= d and closed_at < d + interval '1 day') as outflow
from generate_series(current_date - (%s - 1), current_date, interval '1 day') d order by day
"""
REPORT_FAMILY = """
select root_cause_family, kind, owner_lane, count(*) as items, sum(cells_affected) as cells_affected,
       count(distinct coalesce(ticker, company_id::text)) as companies
from ops.exception_queue where closed_at is null
group by root_cause_family, kind, owner_lane order by sum(cells_affected) desc, root_cause_family limit %s
"""


def report(conn, days: int = 14, top: int = 25) -> str:
    """PIPELINE.md section 6: queue size, inflow vs outflow per day, open families ranked by cells affected."""
    with conn.cursor() as cur:
        cur.execute(f"set local statement_timeout = {STATEMENT_TIMEOUT_MS}")
        cur.execute("select count(*) from ops.exception_queue where closed_at is null")
        open_n = cur.fetchone()[0]
        cur.execute(REPORT_FLOW, (days,))
        flow = cur.fetchall()
        cur.execute(REPORT_FAMILY, (top,))
        fam = cur.fetchall()
    conn.rollback()
    tin, tout = sum(f[1] for f in flow), sum(f[2] for f in flow)
    lines = [f"open items: {open_n}", "day | inflow | outflow"]
    lines += [f"{d} | {i} | {o}" for d, i, o in flow]
    verdict = "outflow >= inflow" if tout >= tin else "INFLOW EXCEEDS OUTFLOW"
    lines.append(f"last {days} days: inflow {tin}, outflow {tout} ({verdict})")
    lines.append("open by root_cause_family, ranked by cells affected across companies")
    lines.append("family | kind | owner | items | cells_affected | companies")
    lines += [" | ".join(str(x) for x in r) for r in fam]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    ld, rp, cl = (sub.add_parser(n) for n in ("load", "report", "close"))
    for p in (ld, rp, cl):
        p.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    g = ld.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    ld.add_argument("--extra-csv", action="append", default=[], type=Path)
    ld.add_argument("--root", type=Path, default=ROOT)
    ld.add_argument(
        "--sync-closed",
        action="store_true",
        help="with --apply: also close open rows the sources no longer list (fails closed per kind). Incremental: only "
        "the companies whose display state or proofs changed since the watermark",
    )
    ld.add_argument(
        "--full",
        action="store_true",
        help="with --apply --sync-closed: every company, committed a slice at a time; exit 1 when companies are left "
        "(run it again: it starts with them)",
    )
    op = sub.add_parser(
        "orphans",
        help="every company: queue the ones whose display rows point at gone facts or that serve nothing; exit 1 if any",
    )
    op.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    rp.add_argument("--days", type=int, default=14)
    rp.add_argument("--top", type=int, default=25)
    cl.add_argument("key")
    cl.add_argument("--by", required=True)
    cl.add_argument("--rule-id")
    cl.add_argument("--test-path")
    cl.add_argument("--hide-class")
    cl.add_argument("--evidence")
    a = ap.parse_args(argv)

    if a.cmd == "load" and a.apply and a.sync_closed and a.db_url:
        import psycopg

        budget = None if a.full else SYNC_BUDGET_S
        with psycopg.connect(a.db_url) as conn:
            out = sync(
                conn,
                a.root,
                a.extra_csv,
                budget_s=budget,
                full=a.full,
                on_rows=lambda rows: print(format_counts(rows)),
            )
        print(out["loaded"])
        print("sync-closed:", out["closed"])
        print("scope:", out["scope"])
        return 1 if out["scope"].get("failed") or out["scope"].get("remaining") else 0
    if a.cmd == "load":
        live = None
        deadline = time.monotonic() + SYNC_BUDGET_S
        if a.apply and a.db_url:
            import psycopg

            live = psycopg.connect(a.db_url)
        rows = build(a.root, a.extra_csv, live, deadline=deadline)
        print(format_counts(rows))
        if a.dry_run and not a.db_url:
            print("dry run: files only (no --db-url / DATABASE_URL), nothing written")
            return 0
        if not a.db_url:
            print("--apply needs --db-url or DATABASE_URL", file=sys.stderr)
            return 2
        import psycopg

        if live is not None:
            live.close()
        with psycopg.connect(a.db_url) as conn:
            print(load(conn, rows, apply=a.apply, deadline=deadline))
        return 0
    if not a.db_url:
        print("--db-url or DATABASE_URL required", file=sys.stderr)
        return 2
    import psycopg

    with psycopg.connect(a.db_url) as conn:
        if a.cmd == "orphans":
            out = orphan_sync(conn)
            found = out["companies"]
            print(
                f"display orphan check: {out['checked']} companies, {len(found)} blank or partly blank: {found[:200]}"
            )
            return 1 if found else 0
        if a.cmd == "report":
            print(report(conn, a.days, a.top))
            return 0
        ok = close_item(
            conn, a.key, a.by, a.rule_id, a.test_path, a.hide_class, a.evidence
        )
        print("closed" if ok else "no open item with that key")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
