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
      [--top 100] [--random 50] [--seed 1] [--max-connections 40] [--wall-minutes 30] [--out report.json]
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
        return None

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
            cell = table[(stage, metric_names.get(mid, f"metric_{mid}"), grain_of(label))]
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
        return f"grain_missing:{grain}" if grain == "Q" and not store_has_grain else "no_display_state_row"
    display, hide = display_row
    if display != "SHOWN_VALUE":
        return f"not_shown:{display}" + (f"/{hide}" if hide else "")
    return f"not_proven:{verdict or 'no_proof'}"


def reasons_for_lost(
    conn: Any, lost: list[tuple], off: dict[str, list[dict]], shown_fact_ids: dict[int, set[int]]
) -> dict[tuple, str]:
    """key -> reason string. One batched query per kind, never per row."""
    off_rows = {row_key(s, r): r for s, rows in off.items() for r in rows}
    missing: dict[tuple, set[int]] = {}
    all_ids: set[int] = set()
    companies: set[int] = set()
    for k in lost:
        ids = set(off_rows[k].get("source_fact_ids") or []) - shown_fact_ids.get(k[1], set())
        missing[k] = ids
        all_ids |= ids
        companies.add(k[1])
    info: dict[int, tuple] = {}  # core.fact id -> (company, concept, start, end, ptype)
    display: dict[tuple, tuple] = {}
    proof: dict[tuple, str] = {}
    store_q: set[int] = set()
    if all_ids:
        with conn.cursor() as cur:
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
            cur.execute(
                """select company_id, data_point, grain, period_end, display, hide_class
                   from analytics.cell_display_state where company_id = any(%s)""",
                (sorted(companies),),
            )
            for company_id, dp, grain, end, disp, hide in cur.fetchall():
                display[(company_id, dp, grain, end)] = (disp, hide)
                if grain == "Q":
                    store_q.add(company_id)
            cur.execute(
                """select distinct on (company_id, data_point_name, period_grain, period_end)
                          company_id, data_point_name, period_grain, period_end, verdict
                   from analytics.cell_proof
                   where basis = 'latest' and company_id = any(%s)
                   order by company_id, data_point_name, period_grain, period_end, proved_at desc, id desc""",
                (sorted(companies),),
            )
            for company_id, dp, grain, end, verdict in cur.fetchall():
                proof[(company_id, dp, grain, end)] = verdict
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
            reasons.add(f"{name}:" + classify_input(g, dr, verdict, company_id in store_q))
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
        for x in (os.environ.get(common_flags.ENV_ENABLED, "")).replace(",", " ").split()
        if x != RULE
    ]
    if on:
        ids.append(RULE)
    if ids:
        os.environ[common_flags.ENV_ENABLED] = ",".join(ids)
    else:
        os.environ.pop(common_flags.ENV_ENABLED, None)


class _NoConnectPsycopg:
    """expanded_metrics reconnects through psycopg.connect on a dropped connection; that new connection would
    write. Here it cannot."""

    def __init__(self, real: Any):
        self._real = real

    def connect(self, *a: Any, **kw: Any) -> Any:
        raise RuntimeError("dry run: no new connections")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def run_stages(conn: CaptureConn, ciks: set[str], errors: list[str]) -> dict[str, list[dict]]:
    """Runs every switched calculator with the current flag; returns captured rows per stage."""
    from scrooner_pipeline.mapper import calculate, expanded_metrics, price_metrics, ttm

    def record_error(_conn: Any, _table: str, cik: str, stage: str, exc: Exception) -> None:
        errors.append(f"{stage}:{cik}:{type(exc).__name__}:{str(exc)[:120]}")

    def safe_rollback(c: Any, **_kw: Any) -> Any:
        try:
            c._real.rollback()
        except Exception:
            pass
        return c

    saved = []
    for mod in (calculate, ttm, expanded_metrics, price_metrics):
        saved.append((mod, "log_error", mod.log_error, "safe_rollback", mod.safe_rollback))
        mod.log_error, mod.safe_rollback = record_error, safe_rollback
    real_psycopg = expanded_metrics.psycopg
    expanded_metrics.psycopg = _NoConnectPsycopg(real_psycopg)
    out: dict[str, list[dict]] = {}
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
            before = len(conn.rows)
            fn(conn, ciks)
            out[name] = conn.rows[before:]
    finally:
        expanded_metrics.psycopg = real_psycopg
        for mod, a, fa, b, fb in saved:
            setattr(mod, a, fa)
            setattr(mod, b, fb)
    return out


def load_shown_fact_ids(conn: Any, company_ids: list[int]) -> dict[int, set[int]]:
    out: dict[int, set[int]] = defaultdict(set)
    with conn.cursor() as cur:
        for cid in company_ids:  # one read per company (view is keyed by company_id); not per row
            cur.execute(
                "select unnest(source_fact_ids) from analytics.shown_cell where company_id = %s and cell_state = 'value'",
                (cid,),
            )
            out[cid] = {r[0] for r in cur.fetchall()}
    return out


def render(table: dict[tuple[str, str, str], Cell]) -> str:
    lines = ["stage       metric                        grain  off    on   lost gained diffs"]
    for (stage, metric, grain), c in sorted(table.items()):
        lines.append(
            f"{stage:<11} {metric:<29} {grain:<5} {c.off:>5} {c.on:>5} {c.lost:>5} {c.gained:>6} {c.diffs:>5}"
        )
    return "\n".join(lines)


def to_json(table: dict, reasons: Counter, errors: list[str], meta: dict) -> dict:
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--universe", required=True)
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--random", type=int, default=50)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-connections", type=int, default=40)
    ap.add_argument("--wall-minutes", type=float, default=30)
    ap.add_argument("--out")
    args = ap.parse_args(argv)

    import psycopg

    from scrooner_pipeline.common.config import settings

    sample = sample_companies(args.universe, args.top, args.random, args.seed)
    started = time.monotonic()
    real = psycopg.connect(settings.database_url, autocommit=True)
    try:
        real.execute(f"set statement_timeout = '{STATEMENT_TIMEOUT}'")
        real.execute("set default_transaction_read_only = on")
        (n_conn,) = real.execute("select count(*) from pg_stat_activity").fetchone()
        if n_conn >= args.max_connections:
            print(f"STOP: pg_stat_activity = {n_conn} >= {args.max_connections}", file=sys.stderr)
            return 2
        metric_names = dict(
            real.execute("select id, metric_name from analytics.metric_definition").fetchall()
        )
        conn = CaptureConn(real)
        ciks = {cik for _cid, cik, _r in sample}
        errors: list[str] = []
        set_flag(False)
        off = run_stages(conn, ciks, errors)
        elapsed_off = time.monotonic() - started
        if elapsed_off > args.wall_minutes * 60 / 2:
            print(f"STOP: flag-off pass took {elapsed_off:.0f}s, on pass would exceed the cap", file=sys.stderr)
            return 3
        set_flag(True)
        on = run_stages(conn, ciks, errors)
        set_flag(False)
        table, lost = compare(off, on, metric_names)
        shown = load_shown_fact_ids(real, [c for c, _k, _r in sample])
        why = reasons_for_lost(real, lost, off, shown)
        reasons: Counter = Counter()
        for k, reason in why.items():
            stage, _co, mid, _s, _e, label = k
            c = table[(stage, metric_names.get(mid, f"metric_{mid}"), grain_of(label))]
            c.lost_reasons[reason] += 1
            reasons[reason] += 1
        meta = {
            "companies": len(sample),
            "pg_stat_activity": n_conn,
            "seconds": round(time.monotonic() - started),
            "flag": RULE,
        }
        print(render(table))
        print("lost reasons:", json.dumps(dict(reasons.most_common(15)), indent=1))
        print("errors:", len(errors), errors[:5])
        if args.out:
            with open(args.out, "w") as fh:
                json.dump(to_json(table, reasons, errors, meta), fh, indent=1, default=str)
    finally:
        set_flag(False)
        real.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
