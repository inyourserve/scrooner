"""Read-only dry run of rule `serve.shown_cell_path@1` (PIPELINE.md section 7, M3 readiness).

Runs every switched metric calculator (calculate, ttm growth/margins/returns, expanded_metrics, price_metrics) over a
company sample twice, flag off then flag on, against a CAPTURING connection: the metric_value delete and insert
statements are recorded, never executed, commit is a no-op, and the session is `default_transaction_read_only`. It then
reports per stage x metric x grain (FY, Q, TTM): rows off, rows on, rows lost (value off, none on), rows gained, value
diffs (Decimal, count and top examples), and for every lost row the reason (grain missing, no display state, not
shown, shown but not PROVEN), derived from the off row's input fact ids that the shown view does not carry.

Limits (stated, not hidden): expanded_metrics reads some upstream metric_value rows already stored (ebitda, fcf), the
same in both passes, so its "on" pass does not carry an upstream flag effect; the shown view is read as it is live (the
0140 live join until 0143's swap, the 0143 store afterwards).

usage (from pipeline/, .env in the cwd):
  python -m scrooner_pipeline.mapper.shown_path_dry_run --universe ../doc/data-moat/team/top1000/universe_5000.csv \\
      [--top 100] [--random 50] [--seed 1] [--max-connections 40] [--wall-minutes 30] [--out report.json] \\
      [--stages calculate,growth,ttm_margins,ttm_returns] [--shard i/n]
  python -m scrooner_pipeline.mapper.shown_path_dry_run --merge shard0.json shard1.json ... --out report.json

--shard i/n keeps companies with company_id mod n == i (run n shards in parallel, one connection each, then --merge).
A calculator error for one company (statement timeout, any psycopg error) is recorded as {stage, cik, company_id,
error_class, pass}; that company is dropped from that stage's comparison in BOTH passes and the run continues on the
same connection (a reconnect request is answered with the same read-only capture connection after a rollback).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import errors as psycopg_errors

from scrooner_pipeline.common import rule_flags as common_flags

RULE = "serve.shown_cell_path@1"
STATEMENT_TIMEOUT = "120s"
MAX_EXAMPLES = 5
YTD_MIN_DAYS = 100  # a duration longer than a quarter is a YTD span
FY_MIN_DAYS = 340


# --------------------------------------------------------------------------------------------------------------------
# capture connection
# --------------------------------------------------------------------------------------------------------------------
def _is_metric_value_write(sql: str) -> bool:
    s = " ".join(sql.lower().split())
    return s.startswith("delete from analytics.metric_value") or s.startswith(
        "insert into analytics.metric_value"
    )


class CaptureCursor:
    def __init__(self, conn: "CaptureConn", real: Any):
        self._conn, self._real = conn, real

    def __enter__(self) -> "CaptureCursor":
        self._real.__enter__()
        return self

    def __exit__(self, *a: Any) -> Any:
        return self._real.__exit__(*a)

    def execute(self, sql: Any, params: Any = None, **kw: Any) -> Any:
        if isinstance(sql, str) and _is_metric_value_write(sql):
            self._conn.deletes += 1
            return self
        self._real.execute(sql, params, **kw)
        return self

    def executemany(self, sql: Any, rows: Any, **kw: Any) -> None:
        if isinstance(sql, str) and _is_metric_value_write(sql):
            self._conn.rows.extend(dict(r) for r in rows)
            return
        self._real.executemany(sql, rows, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class CaptureConn:
    """Wraps a psycopg connection: reads pass through, metric_value writes are captured, commit does nothing."""

    def __init__(self, real: Any):
        self._real = real
        self.rows: list[dict] = []
        self.deletes = 0

    def cursor(self, *a: Any, **kw: Any) -> CaptureCursor:
        return CaptureCursor(self, self._real.cursor(*a, **kw))

    def commit(self) -> None:
        """A captured commit has nothing to persist (writes are captured, never sent), so it ENDS the read
        transaction with a real rollback. A no-op here left the session idle in transaction while Python computed,
        and the role's idle_in_transaction_session_timeout (0145, 10 min) closed the connection."""
        self._real.rollback()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


# --------------------------------------------------------------------------------------------------------------------
# comparison (pure)
# --------------------------------------------------------------------------------------------------------------------
def grain_of(period_label: str | None) -> str:
    if period_label == "FY":
        return "FY"
    if period_label == "TTM":
        return "TTM"
    return "Q"


def row_key(stage: str, r: dict) -> tuple:
    return (
        stage,
        r["company_id"],
        r["metric_definition_id"],
        r["period_start"],
        r["period_end"],
        r["period_label"],
    )


@dataclass
class Cell:
    off: int = 0  # rows with a value, flag off
    on: int = 0
    lost: int = 0
    gained: int = 0
    diffs: int = 0
    off_null_rows: int = 0
    on_null_rows: int = 0
    examples: list[dict] = field(default_factory=list)
    lost_examples: list[dict] = field(default_factory=list)
    lost_reasons: Counter = field(default_factory=Counter)


def _val(r: dict | None) -> Decimal | None:
    return None if r is None else r["value"]


def compare(
    off: dict[str, list[dict]],
    on: dict[str, list[dict]],
    metric_names: dict[int, str],
) -> tuple[dict[tuple[str, str, str], Cell], list[tuple]]:
    """(stage, metric, grain) -> Cell, and the keys of lost rows (for the reason pass)."""
    table: dict[tuple[str, str, str], Cell] = defaultdict(Cell)
    lost_keys: list[tuple] = []
    for stage in sorted(set(off) | set(on)):
        o = {row_key(stage, r): r for r in off.get(stage, [])}
        n = {row_key(stage, r): r for r in on.get(stage, [])}
        for k in sorted(set(o) | set(n), key=repr):
            ro, rn = o.get(k), n.get(k)
            _s, company_id, mid, start, end, label = k
            cell = table[
                (stage, metric_names.get(mid, f"metric_{mid}"), grain_of(label))
            ]
            vo, vn = _val(ro), _val(rn)
            if ro is not None:
                cell.off += vo is not None
                cell.off_null_rows += vo is None
            if rn is not None:
                cell.on += vn is not None
                cell.on_null_rows += vn is None
            ex = {
                "company_id": company_id,
                "period_end": str(end),
                "label": label,
                "off": None if vo is None else str(vo),
                "on": None if vn is None else str(vn),
                "on_reason": None if rn is None else rn.get("is_null_reason"),
            }
            if vo is not None and vn is None:
                cell.lost += 1
                lost_keys.append(k)
                if len(cell.lost_examples) < MAX_EXAMPLES:
                    cell.lost_examples.append(ex)
            elif vo is None and vn is not None:
                cell.gained += 1
            elif vo is not None and vn is not None and vo != vn:
                cell.diffs += 1
                if len(cell.examples) < MAX_EXAMPLES:
                    cell.examples.append(ex)
    return dict(table), lost_keys


# --------------------------------------------------------------------------------------------------------------------
# lost-row reasons
# --------------------------------------------------------------------------------------------------------------------
def span_grain(start: date | None, end: date, period_type: str) -> str:
    if period_type == "instant" or start is None:
        return "I"
    days = (end - start).days
    if days >= FY_MIN_DAYS:
        return "FY"
    return "YTD" if days >= YTD_MIN_DAYS else "Q"


def classify_input(
    grain: str, display_row: tuple | None, verdict: str | None, store_has_grain: bool
) -> str:
    """Why an input cell is not in the shown view. display_row = (display, hide_class) or None."""
    if grain == "YTD":
        return "grain_missing:YTD_span"  # the display state never holds a year-to-date span
    if display_row is None:
        return (
            f"grain_missing:{grain}"
            if grain == "Q" and not store_has_grain
            else "no_display_state_row"
        )
    display, hide = display_row
    if display != "SHOWN_VALUE":
        return f"not_shown:{display}" + (f"/{hide}" if hide else "")
    return f"not_proven:{verdict or 'no_proof'}"


REASONS_TIMEOUT = "300s"
REASONS_BATCH_COMPANIES = 5
UNCLASSIFIED = "unclassified (timeout)"


def reasons_for_lost(
    conn: Any,
    lost: list[tuple],
    off: dict[str, list[dict]],
    shown_fact_ids: dict[int, set[int]] | Any,
) -> dict[tuple, str]:
    """key -> reason string, in batches of REASONS_BATCH_COMPANIES companies, each query under REASONS_TIMEOUT.
    A batch whose query is cancelled gets 'unclassified (timeout)' and the run goes on."""
    by_company: dict[int, list[tuple]] = defaultdict(list)
    for k in lost:
        by_company[k[1]].append(k)
    cids = sorted(by_company)
    out: dict[tuple, str] = {}
    try:
        conn.execute(f"set statement_timeout = '{REASONS_TIMEOUT}'")
        for n in range(0, len(cids), REASONS_BATCH_COMPANIES):
            keys = [
                k for c in cids[n : n + REASONS_BATCH_COMPANIES] for k in by_company[c]
            ]
            try:
                out.update(_reasons_batch(conn, keys, off, shown_fact_ids))
            except psycopg_errors.QueryCanceled:
                try:
                    conn.rollback()
                except Exception:
                    pass
                for k in keys:
                    out[k] = UNCLASSIFIED
    finally:
        if not conn.closed:
            conn.execute(f"set statement_timeout = '{STATEMENT_TIMEOUT}'")
    return out


def _reasons_batch(
    conn: Any,
    lost: list[tuple],
    off: dict[str, list[dict]],
    shown_fact_ids: Any,
) -> dict[tuple, str]:
    off_rows = {row_key(s, r): r for s, rows in off.items() for r in rows}
    missing: dict[tuple, set[int]] = {}
    all_ids: set[int] = set()
    companies: set[int] = set()
    for k in lost:
        ids = set(off_rows[k].get("source_fact_ids") or []) - shown_fact_ids.get(
            k[1], set()
        )
        missing[k] = ids
        all_ids |= ids
        companies.add(k[1])
    info: dict[int, tuple] = {}  # core.fact id -> (company, concept, start, end, ptype)
    display: dict[tuple, tuple] = {}
    proof: dict[tuple, str] = {}
    store_q: set[int] = set()
    if all_ids:
        with conn.cursor() as cur:
            # the cells that contain an input id; the && on source_fact_ids is bounded to this batch's companies
            cur.execute(
                """select cf.company_id, c.name, p.start_date, p.end_date, p.period_type, u.fid
                   from analytics.canonical_fact cf
                   join analytics.canonical_concept c on c.id = cf.canonical_concept_id
                   join core.period p on p.id = cf.period_id
                   cross join lateral unnest(cf.source_fact_ids) as u(fid)
                   where cf.company_id = any(%s) and cf.source_fact_ids && %s::bigint[]""",
                (sorted(companies), sorted(all_ids)),
            )
            for company_id, name, start, end, ptype, fid in cur.fetchall():
                if fid in all_ids:
                    info[fid] = (company_id, name, start, end, ptype)
            # only the (company, data point, grain, period_end) keys the inputs map to
            keys: set[tuple] = set()
            for company_id, name, start, end, ptype in info.values():
                g = span_grain(start, end, ptype)
                gg = "I" if g == "I" else g
                keys.add((company_id, name, gg, end))
                if name.endswith("_resolved"):
                    keys.add((company_id, name[: -len("_resolved")], gg, end))
            ks = sorted(keys, key=repr)
            if ks:
                arr = (
                    [k[0] for k in ks],
                    [k[1] for k in ks],
                    [k[2] for k in ks],
                    [k[3] for k in ks],
                )
                cur.execute(
                    """select d.company_id, d.data_point, d.grain, d.period_end, d.display, d.hide_class
                       from analytics.cell_display_state d
                       join unnest(%s::bigint[], %s::text[], %s::text[], %s::date[])
                            as k(company_id, dp, grain, pe)
                         on d.company_id = k.company_id and d.data_point = k.dp
                        and d.grain = k.grain and d.period_end = k.pe""",
                    arr,
                )
                for company_id, dp, grain, end, disp, hide in cur.fetchall():
                    display[(company_id, dp, grain, end)] = (disp, hide)
                cur.execute(
                    """select distinct on (p.company_id, p.data_point_name, p.period_grain, p.period_end)
                              p.company_id, p.data_point_name, p.period_grain, p.period_end, p.verdict
                       from analytics.cell_proof p
                       join unnest(%s::bigint[], %s::text[], %s::text[], %s::date[])
                            as k(company_id, dp, grain, pe)
                         on p.company_id = k.company_id and p.data_point_name = k.dp
                        and p.period_grain = k.grain and p.period_end = k.pe
                       where p.basis = 'latest'
                       order by p.company_id, p.data_point_name, p.period_grain, p.period_end,
                                p.proved_at desc, p.id desc""",
                    arr,
                )
                for company_id, dp, grain, end, verdict in cur.fetchall():
                    proof[(company_id, dp, grain, end)] = verdict
            cur.execute(
                "select distinct company_id from analytics.cell_display_state"
                " where grain = 'Q' and company_id = any(%s)",
                (sorted(companies),),
            )
            store_q = {r[0] for r in cur.fetchall()}
    out: dict[tuple, str] = {}
    for k, ids in missing.items():
        if not ids:
            out[k] = "no_input_missing_from_shown_view (path logic, not an input)"
            continue
        reasons: set[str] = set()
        for fid in ids:
            if fid not in info:
                reasons.add("input_absent")
                continue
            company_id, name, start, end, ptype = info[fid]
            g = span_grain(start, end, ptype)
            d_grain = "I" if g == "I" else g
            dr = display.get((company_id, name, d_grain, end))
            if dr is None and name.endswith("_resolved"):
                dr = display.get((company_id, name[: -len("_resolved")], d_grain, end))
            verdict = proof.get((company_id, name, d_grain, end))
            reasons.add(
                f"{name}:" + classify_input(g, dr, verdict, company_id in store_q)
            )
        out[k] = "; ".join(sorted(reasons))
    return out


# --------------------------------------------------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------------------------------------------------
def sample_companies(
    universe_csv: str, top: int, n_random: int, seed: int, hi: int = 1000
) -> list[tuple[int, str, int]]:
    """[(company_id, cik, rank)]: ranks 1..top plus n_random drawn from top+1..hi (seeded)."""
    rows = []
    with open(universe_csv, newline="") as fh:
        for r in csv.DictReader(fh):
            if r.get("excluded"):
                continue
            rows.append((int(r["company_id"]), r["cik"], int(r["rank"])))
    rows.sort(key=lambda t: t[2])
    head = [t for t in rows if t[2] <= top]
    pool = [t for t in rows if top < t[2] <= hi]
    rng = random.Random(seed)
    tail = rng.sample(pool, min(n_random, len(pool)))
    return head + sorted(tail, key=lambda t: t[2])


def set_flag(on: bool) -> None:
    ids = [
        x
        for x in (os.environ.get(common_flags.ENV_ENABLED, ""))
        .replace(",", " ")
        .split()
        if x != RULE
    ]
    if on:
        ids.append(RULE)
    if ids:
        os.environ[common_flags.ENV_ENABLED] = ",".join(ids)
    else:
        os.environ.pop(common_flags.ENV_ENABLED, None)


class _SameConnPsycopg:
    """expanded_metrics reconnects through psycopg.connect on an OperationalError (QueryCanceled is one); a new
    connection would write and would not be read-only. Here the reconnect is answered with the SAME capture
    connection after a rollback, so the run continues and nothing new is opened."""

    def __init__(self, real: Any, conn: Any):
        self._real = real
        self._conn = conn

    def connect(self, *a: Any, **kw: Any) -> Any:
        try:
            self._conn._real.rollback()
        except Exception:
            pass
        return self._conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


STAGE_ALIAS = {
    "expanded_metrics": "expanded",
    "price_metrics": "price",
}  # names the calculators log under
STAGE_NAMES = ("calculate", "growth", "ttm_margins", "ttm_returns", "expanded", "price")


def parse_stages(text: str | None) -> list[str]:
    if not text:
        return list(STAGE_NAMES)
    names = [x.strip() for x in text.split(",") if x.strip()]
    bad = [x for x in names if x not in STAGE_NAMES]
    if bad or not names:
        raise ValueError(f"unknown stage(s) {bad}; choose from {','.join(STAGE_NAMES)}")
    return [x for x in STAGE_NAMES if x in names]


def parse_shard(text: str | None) -> tuple[int, int] | None:
    if not text:
        return None
    i, n = (int(x) for x in text.split("/"))
    if n < 1 or not 0 <= i < n:
        raise ValueError(f"--shard {text}: need 0 <= i < n")
    return i, n


def shard_sample(sample: list[tuple[int, str, int]], shard: tuple[int, int] | None):
    if shard is None:
        return sample
    i, n = shard
    return [t for t in sample if t[0] % n == i]


def drop_errored(
    rows: dict[str, list[dict]], bad: set[tuple[str, int]]
) -> dict[str, list[dict]]:
    """Removes every row of a (stage, company_id) that errored in either pass."""
    return {
        stage: [r for r in rs if (stage, r["company_id"]) not in bad]
        for stage, rs in rows.items()
    }


def run_stages(
    conn: CaptureConn,
    ciks: set[str],
    errors: list[dict],
    stages_wanted: list[str] | None = None,
    pass_name: str = "",
    out: dict[str, list[dict]] | None = None,
    timings: dict[str, float] | None = None,
) -> dict[str, list[dict]]:
    """Runs the switched calculators with the current flag; returns captured rows per stage.
    Per-company errors are appended to `errors` as dicts (stage, cik, error_class, pass, message)."""
    from scrooner_pipeline.mapper import calculate, expanded_metrics, price_metrics, ttm

    def record_error(
        _conn: Any, _table: str, cik: str, stage: str, exc: Exception
    ) -> None:
        errors.append(
            {
                "stage": STAGE_ALIAS.get(stage, stage),
                "cik": cik,
                "error_class": type(exc).__name__,
                "pass": pass_name,
                "message": str(exc)[:120],
            }
        )

    def safe_rollback(c: Any, **_kw: Any) -> Any:
        try:
            c._real.rollback()
        except Exception:
            pass
        return c

    saved = []
    for mod in (calculate, ttm, expanded_metrics, price_metrics):
        saved.append(
            (mod, "log_error", mod.log_error, "safe_rollback", mod.safe_rollback)
        )
        mod.log_error, mod.safe_rollback = record_error, safe_rollback
    real_psycopg = expanded_metrics.psycopg
    expanded_metrics.psycopg = _SameConnPsycopg(real_psycopg, conn)
    out = {} if out is None else out
    try:
        stages = {
            "calculate": calculate.calculate,
            "growth": ttm.compute_growth,
            "ttm_margins": ttm.compute_ttm_margins,
            "ttm_returns": ttm.compute_ttm_returns,
            "expanded": expanded_metrics.calculate_expanded_metrics,
            "price": price_metrics.calculate_price_metrics,
        }
        for name, fn in stages.items():
            if stages_wanted is not None and name not in stages_wanted:
                continue
            before = len(conn.rows)
            t0 = time.monotonic()
            try:
                fn(conn, ciks)
            finally:
                out[name] = conn.rows[before:]  # partial rows survive a stage that dies
                took = round(time.monotonic() - t0, 1)
                if timings is not None:
                    timings[f"{pass_name}:{name}"] = took
                print(f"stage {pass_name}:{name} {took}s", file=sys.stderr, flush=True)
    finally:
        expanded_metrics.psycopg = real_psycopg
        for mod, a, fa, b, fb in saved:
            setattr(mod, a, fa)
            setattr(mod, b, fb)
    return out


def load_shown_fact_ids(conn: Any, company_ids: list[int]) -> dict[int, set[int]]:
    out: dict[int, set[int]] = defaultdict(set)
    with conn.cursor() as cur:
        for cid in (
            company_ids
        ):  # one read per company (view is keyed by company_id); not per row
            cur.execute(
                "select unnest(source_fact_ids) from analytics.shown_cell where company_id = %s and cell_state = 'value'",
                (cid,),
            )
            out[cid] = {r[0] for r in cur.fetchall()}
    return out


def render(table: dict[tuple[str, str, str], Cell]) -> str:
    lines = [
        "stage       metric                        grain  off    on   lost gained diffs"
    ]
    for (stage, metric, grain), c in sorted(table.items()):
        lines.append(
            f"{stage:<11} {metric:<29} {grain:<5} {c.off:>5} {c.on:>5} {c.lost:>5} {c.gained:>6} {c.diffs:>5}"
        )
    return "\n".join(lines)


def to_json(table: dict, reasons: Counter, errors: list[dict], meta: dict) -> dict:
    return {
        "meta": meta,
        "errors": errors,
        "lost_reasons": dict(reasons.most_common()),
        "cells": [
            {
                "stage": s,
                "metric": m,
                "grain": g,
                "off": c.off,
                "on": c.on,
                "lost": c.lost,
                "gained": c.gained,
                "diffs": c.diffs,
                "diff_examples": c.examples,
                "lost_examples": c.lost_examples,
                "lost_reasons": dict(c.lost_reasons.most_common()),
            }
            for (s, m, g), c in sorted(table.items())
        ],
    }


def merge_reports(reports: list[dict]) -> dict:
    """Combines shard reports (company-disjoint, so counts add exactly)."""
    cells: dict[tuple, dict] = {}
    for rep_ in reports:
        for c in rep_["cells"]:
            k = (c["stage"], c["metric"], c["grain"])
            m = cells.get(k)
            if m is None:
                cells[k] = json.loads(json.dumps(c))
                continue
            for f in ("off", "on", "lost", "gained", "diffs"):
                m[f] += c[f]
            for f in ("diff_examples", "lost_examples"):
                m[f] = (m[f] + c[f])[:MAX_EXAMPLES]
            lr = Counter(m["lost_reasons"])
            lr.update(c["lost_reasons"])
            m["lost_reasons"] = dict(lr.most_common())
    reasons: Counter = Counter()
    for c in cells.values():
        reasons.update(c["lost_reasons"])
    metas = [r["meta"] for r in reports]
    return {
        "meta": {
            "companies": sum(m.get("companies", 0) for m in metas),
            "partial_shards": [m.get("shard") for m in metas if m.get("partial")],
            "seconds_max": max((m.get("seconds", 0) for m in metas), default=0),
            "shards": [m.get("shard") for m in metas],
            "stages": sorted({x for m in metas for x in m.get("stages", [])}),
            "flag": RULE,
        },
        "errors": [e for r in reports for e in r["errors"]],
        "lost_reasons": dict(reasons.most_common()),
        "cells": [cells[k] for k in sorted(cells)],
    }


def finish_report(
    table: dict,
    lost: list[tuple],
    errors: list[dict],
    meta: dict,
    out_path: str | None,
    reasons_fn: Any,
    metric_names: dict[int, str],
) -> Counter:
    """Writes the off/on comparison FIRST (reasons_status=pending), then adds lost-row reasons and rewrites it.
    A failing reasons step leaves the comparison on disk with reasons_status=failed."""
    reasons: Counter = Counter()

    def write() -> None:
        if out_path:
            with open(out_path, "w") as fh:
                json.dump(
                    to_json(table, reasons, errors, meta), fh, indent=1, default=str
                )

    meta["reasons_status"] = "pending"
    write()
    try:
        why = reasons_fn()
        for k, reason in why.items():
            stage, _co, mid, _s, _e, label = k
            c = table[(stage, metric_names.get(mid, f"metric_{mid}"), grain_of(label))]
            c.lost_reasons[reason] += 1
            reasons[reason] += 1
        meta["reasons_status"] = "partial_timeouts" if UNCLASSIFIED in reasons else "ok"
    except Exception as exc:  # the comparison is already safe on disk
        meta["reasons_status"] = f"failed:{type(exc).__name__}:{str(exc)[:120]}"
    write()
    return reasons


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--universe")
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--random", type=int, default=50)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-connections", type=int, default=40)
    ap.add_argument("--wall-minutes", type=float, default=30)
    ap.add_argument("--stages", help="comma list of " + ",".join(STAGE_NAMES))
    ap.add_argument("--shard", help="i/n: company_id mod n == i")
    ap.add_argument(
        "--merge", nargs="+", help="shard report JSONs to combine (no database)"
    )
    ap.add_argument("--out")
    args = ap.parse_args(argv)

    if args.merge:
        reports = [json.load(open(f)) for f in args.merge]
        merged = merge_reports(reports)
        if args.out:
            with open(args.out, "w") as fh:
                json.dump(merged, fh, indent=1, default=str)
        print(
            f"merged {len(reports)} shards: {merged['meta']['companies']} companies, {len(merged['errors'])} errors"
        )
        return 0
    if not args.universe:
        ap.error("--universe is required unless --merge")
    stages_wanted = parse_stages(args.stages)
    shard = parse_shard(args.shard)

    import psycopg

    from scrooner_pipeline.common.config import settings

    sample = shard_sample(
        sample_companies(args.universe, args.top, args.random, args.seed), shard
    )
    cik_company = {cik: cid for cid, cik, _r in sample}
    started = time.monotonic()
    real = psycopg.connect(settings.database_url, autocommit=True)
    try:
        real.execute(f"set statement_timeout = '{STATEMENT_TIMEOUT}'")
        real.execute("set default_transaction_read_only = on")
        (n_conn,) = real.execute("select count(*) from pg_stat_activity").fetchone()
        if n_conn >= args.max_connections:
            print(
                f"STOP: pg_stat_activity = {n_conn} >= {args.max_connections}",
                file=sys.stderr,
            )
            return 2
        metric_names = dict(
            real.execute(
                "select id, metric_name from analytics.metric_definition"
            ).fetchall()
        )
        conn = CaptureConn(real)
        ciks = {cik for _cid, cik, _r in sample}
        errors: list[dict] = []
        timings: dict[str, float] = {}
        off: dict[str, list[dict]] = {}
        on: dict[str, list[dict]] = {}
        partial = None
        set_flag(False)
        try:
            run_stages(conn, ciks, errors, stages_wanted, "off", off, timings)
        except psycopg.Error as exc:
            if not real.closed:
                raise
            partial = f"off:{type(exc).__name__}:{str(exc)[:120]}"
        elapsed_off = time.monotonic() - started
        if elapsed_off > args.wall_minutes * 60 / 2:
            print(
                f"STOP: flag-off pass took {elapsed_off:.0f}s, on pass would exceed the cap",
                file=sys.stderr,
            )
            return 3
        set_flag(True)
        if partial is None:
            try:
                run_stages(conn, ciks, errors, stages_wanted, "on", on, timings)
            except psycopg.Error as exc:
                if not real.closed:
                    raise
                partial = f"on:{type(exc).__name__}:{str(exc)[:120]}"
        set_flag(False)
        if partial is not None:
            # the connection is gone: write what the run has, mark it partial, stop this shard cleanly
            print(
                f"STOP: connection closed ({partial}); partial report", file=sys.stderr
            )
            if args.out:
                meta = {
                    "companies": len(sample),
                    "partial": partial,
                    "stage_seconds": timings,
                    "stages": stages_wanted,
                    "shard": args.shard,
                    "seconds": round(time.monotonic() - started),
                    "flag": RULE,
                }
                with open(args.out, "w") as fh:
                    json.dump(
                        {
                            "meta": meta,
                            "errors": errors,
                            "lost_reasons": {},
                            "cells": [],
                        },
                        fh,
                        indent=1,
                        default=str,
                    )
            return 4
        for e in errors:
            e["company_id"] = cik_company.get(e["cik"])
        bad = {
            (e["stage"], e["company_id"]) for e in errors if e["company_id"] is not None
        }
        off, on = drop_errored(off, bad), drop_errored(on, bad)
        table, lost = compare(off, on, metric_names)
        meta = {
            "companies": len(sample),
            "pg_stat_activity": n_conn,
            "seconds": round(time.monotonic() - started),
            "flag": RULE,
            "stages": stages_wanted,
            "shard": args.shard,
            "stage_seconds": timings,
            "excluded_stage_companies": len(bad),
        }

        def reasons_fn() -> dict[tuple, str]:
            shown = load_shown_fact_ids(real, [c for c, _k, _r in sample])
            return reasons_for_lost(real, lost, off, shown)

        reasons = finish_report(
            table, lost, errors, meta, args.out, reasons_fn, metric_names
        )
        print(render(table))
        print("lost reasons:", json.dumps(dict(reasons.most_common(15)), indent=1))
        print("reasons_status:", meta["reasons_status"])
        print("errors (company excluded from that stage):", len(errors), errors[:5])
    finally:
        set_flag(False)
        real.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
