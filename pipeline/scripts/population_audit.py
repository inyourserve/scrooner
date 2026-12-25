"""Population audit (launch item 3): a seeded stratified random sample of SHOWN_VALUE cells across every company with
display state, each checked against the cited filing's own fsn.* facts by the automated draw checker, with a measured
error rate and 95% upper bounds per stratum and pooled. Method: certification/population_audit.py.

  python pipeline/scripts/population_audit.py --n 2400 --seed population-audit-2026-12-21 \
      --out-dir data-team/strategy/audit --date 2026-12-21 --workers 4

Writes OUT/population-audit-<date>.md (seed, method, per-stratum table, every mismatch) and
OUT/population-audit-<date>-cells.csv (every drawn cell with its outcome). Read-only on the database (SELECT only,
read-only sessions, statement_timeout per read); no SEC requests.

Each finished company is appended to OUT/population-audit-<date>-shard<i>of<n>-checkpoint.jsonl; after a wall-cap hit
(exit 3) or a failure, the same command (keep --frame-cache) checks only the rest. Removed once the CSV is written.
Env (milliseconds / seconds): AUDIT_FRAME_TIMEOUT_MS (frame and detail reads, default 600000; the frame read took 147 s on a loaded DB), AUDIT_READ_TIMEOUT_MS
(each checker read, 60000), AUDIT_WALL_CLOCK_S (--wall-clock-s default, 3600).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import os
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import psycopg

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import population_audit as pa
from scrooner_pipeline.orchestrator import cohort

FRAME_TIMEOUT_MS = int(os.environ.get("AUDIT_FRAME_TIMEOUT_MS") or 600000)
READ_TIMEOUT_MS = int(os.environ.get("AUDIT_READ_TIMEOUT_MS") or 60000)
WALL_CLOCK_S = int(os.environ.get("AUDIT_WALL_CLOCK_S") or 3600)


def _connect() -> psycopg.Connection:
    conn = psycopg.connect(
        os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10
    )
    conn.read_only = True
    return conn


class WallCap(RuntimeError):
    pass


def _write_cells(path: str, results: list[dict]) -> None:
    """Atomic: a runner treats a non-empty cells CSV as a finished shard."""
    with open(path + ".tmp", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(results[0]))
        w.writeheader()
        w.writerows(results)
    os.replace(path + ".tmp", path)


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.2f}%"


def _row(t: pa.Tally) -> str:
    bar = "yes" if t.decided and t.upper_cp <= pa.BAR_UPPER_95 else "no"
    return (
        f"| {t.name} | {t.population:,} | {t.drawn} | {t.match} | {t.mismatch} | {t.needs_read} | {_pct(t.rate)} "
        f"| {_pct(t.upper_cp) if t.decided else 'n/a'} | {_pct(t.upper_wilson) if t.decided else 'n/a'} "
        f"| {_pct(t.conservative_upper_cp) if t.drawn else 'n/a'} | {bar} |"
    )


HEAD = (
    "| stratum | shown cells | drawn | auto-match | mismatch | needs read | error rate | 95% upper (CP) "
    "| 95% upper (Wilson) | 95% upper, reads as errors (CP) | CP upper <= 1.5% |\n"
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n", type=int, default=2400)
    ap.add_argument("--seed", required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument(
        "--cover-company",
        action="store_true",
        help="one drawn cell per company x statement family first (n must be at least the number of pairs)",
    )
    ap.add_argument(
        "--wall-clock-s",
        type=int,
        default=WALL_CLOCK_S,
        help="stop checking after this many seconds (a full-coverage draw of ~14,000 cells needs ~4 h)",
    )
    ap.add_argument(
        "--shard",
        help="i/n (n <= 4): check only the drawn cells of companies with company_id %% n == i-1; the draw itself is the "
        "same in every shard (same frame, n, seed). Writes population-audit-<date>-shard<i>of<n>-cells.csv only",
    )
    ap.add_argument(
        "--merge-cells",
        nargs="+",
        type=Path,
        help="skip checking: build the report from these shard cells CSVs (same frame cache, n and seed)",
    )
    ap.add_argument(
        "--frame-cache",
        type=Path,
        help="gzip CSV of the frame read: written on first run, reused after",
    )
    a = ap.parse_args(argv)
    try:
        shard = pa.parse_shard(a.shard)
    except ValueError as e:
        ap.error(str(e))
    if not 1 <= a.workers <= 6:
        ap.error("--workers must be 1..6 (shared pooler)")
    t0 = time.time()

    ranks = {cid: r for r, _t, cid in cohort.summary_members()}
    tickers = {cid: t for _r, t, cid in cohort.summary_members()}
    statements = dc.registry_statements()
    cache = a.frame_cache
    if cache is not None and cache.exists():
        with gzip.open(cache, "rt", newline="") as fh:
            rd = csv.reader(fh)
            gap_cells, gap_cos = (int(x) for x in next(rd))
            raw = [(int(r[0]), r[1], r[2], r[3], r[4]) for r in rd]
        print(f"frame read from {cache}", flush=True)
    else:
        with _connect() as conn:
            conn.execute(f"set statement_timeout = {FRAME_TIMEOUT_MS}")
            raw, gap_cells, gap_cos = pa.split_frame(
                conn.execute(pa.FRAME_SQL).fetchall()
            )
        if cache is not None:
            tmp = cache.with_name(cache.name + ".tmp")
            with gzip.open(tmp, "wt", newline="") as fh:
                w = csv.writer(fh)
                w.writerow([gap_cells, gap_cos])
                w.writerows(raw)
            tmp.replace(cache)
    frame = pa.build_frame(raw, ranks, statements)
    del raw
    frame_cos = len({k.company_id for k in frame})
    sha = pa.frame_sha256(frame)
    sizes = pa.stratum_sizes(frame)
    if a.cover_company and a.n < pa.coverage_pairs(frame):
        ap.error(
            f"--cover-company needs --n >= {pa.coverage_pairs(frame)} (company x statement pairs)"
        )
    drawn = pa.draw_frame(frame, a.n, a.seed, cover_company=a.cover_company)
    if a.cover_company:
        miss = pa.uncovered_pairs(frame, drawn)
        print(
            f"company x statement pairs without a drawn cell: {len(miss)}", flush=True
        )
    n_drawn = len(drawn)
    if shard[1] > 1:
        drawn = pa.shard_draw(drawn, shard)
    if a.merge_cells:
        drawn = []
    print(
        f"frame {len(frame):,} cells / {frame_cos:,} companies sha {sha[:12]}; drawn {n_drawn}; this shard {shard[0]}/{shard[1]}: {len(drawn)}",
        flush=True,
    )
    del frame
    stem = a.out_dir / f"population-audit-{a.date}"
    ckpt = None
    done: dict[int, list[dict]] = {}
    if not a.merge_cells:
        ckpt = pa.Checkpoint(
            Path(f"{stem}-shard{shard[0]}of{shard[1]}-checkpoint.jsonl"),
            {
                "seed": a.seed,
                "n": a.n,
                "cover_company": a.cover_company,
                "frame_sha256": sha,
                "audit": pa.AUDIT_VERSION,
                "checker": dck.CHECKER_VERSION,
                "shard": list(shard),
            },
        )
        done = dict(ckpt.done)
        if done:
            print(f"resume: {len(done)} companies from the checkpoint", flush=True)
    drawn_here = len(drawn)
    drawn = [k for k in drawn if k.company_id not in done]
    with _connect() as conn:
        conn.execute(f"set statement_timeout = {FRAME_TIMEOUT_MS}")
        rows = (
            []
            if not drawn
            else conn.execute(
                pa.DETAIL_SQL,
                {
                    "cid": [k.company_id for k in drawn],
                    "dp": [k.data_point for k in drawn],
                    "pe": [k.period_end for k in drawn],
                    "g": [k.grain for k in drawn],
                },
            ).fetchall()
        )
        got = {(int(r[0]), r[1], str(r[2])[:10], r[3]) for r in rows}
        missing = [
            k
            for k in drawn
            if (k.company_id, k.data_point, k.period_end, k.grain) not in got
        ]
        for cid in [c for c in {int(r[0]) for r in rows} if c not in tickers]:
            tickers[cid] = ""
        need = [c for c in tickers if not tickers[c]]
        if need:
            for cid, tk in conn.execute(
                "select id, coalesce(primary_ticker, '') from core.company where id = any(%s)",
                (need,),
            ).fetchall():
                tickers[int(cid)] = tk
    if missing:
        print(
            f"warning: {len(missing)} drawn keys vanished between frame and detail read",
            flush=True,
        )

    key_of = {(k.company_id, k.data_point, k.period_end, k.grain): k for k in drawn}
    by_co: dict[int, list[tuple[pa.FrameKey, tuple]]] = defaultdict(list)
    for r in rows:
        k = key_of[(int(r[0]), r[1], str(r[2])[:10], r[3])]
        by_co[k.company_id].append((k, tuple(r)))

    local = threading.local()

    def check(cid: int) -> list[dict]:
        if time.time() - t0 > a.wall_clock_s:
            raise WallCap
        if not hasattr(local, "src"):
            local.src = dc.SqlFactSource(_connect(), timeout_ms=READ_TIMEOUT_MS)
        items = by_co[cid]
        cells = [pa.to_cell(r) for _k, r in items]
        broken = False
        try:
            checks = dc.auto_check(cells, local.src)
        except dc.SourceBroken as e:
            broken = True
            checks = [
                dck.AutoCheck(
                    c.data_point, c.fiscal_year, dck.NEEDS_READ, "none", None, str(e)
                )
                for c in cells
            ]
        if checks is None:
            checks = [
                dck.AutoCheck(
                    c.data_point,
                    c.fiscal_year,
                    dck.NEEDS_READ,
                    "none",
                    None,
                    "no filing read",
                )
                for c in cells
            ]
        out = []
        for (k, _r), c, ch in zip(items, cells, checks, strict=True):
            out.append(
                {
                    "stratum": k.stratum,
                    "rank_band": k.band,
                    "statement": k.statement,
                    "badge_class": k.bclass,
                    "company_id": cid,
                    "ticker": tickers.get(cid, ""),
                    "data_point": c.data_point,
                    "period_end": c.period_end,
                    "grain": k.grain,
                    "shown_value": str(c.value),
                    "filing_value": ""
                    if ch.filing_value is None
                    else str(ch.filing_value),
                    "accession": c.accession,
                    "r_page": c.r_page,
                    "badge": c.badge or "",
                    "claim_tag": c.tag,
                    "parts": len(c.parts),
                    "outcome": ch.outcome,
                    "method": ch.method,
                    "cause": pa.cause_of(ch, c.value or Decimal(0))
                    if ch.outcome == dck.AUTO_MISMATCH
                    else "",
                    "detail": ch.detail,
                }
            )
        # a broken-source result is not a finding about the cells: leave the company for a rerun to check again
        if ckpt is not None and not broken:
            ckpt.add(cid, out)
        return out

    results: list[dict] = []
    if a.merge_cells:
        for path in a.merge_cells:
            with open(path, newline="") as fh:
                results += list(csv.DictReader(fh))
        drawn_here = len(results)  # only its length is reported below
    else:
        results += [row for rows_ in done.values() for row in rows_]
        try:
            with ThreadPoolExecutor(max_workers=a.workers) as ex:
                for i, out in enumerate(ex.map(check, sorted(by_co)), 1):
                    results += out
                    if i % 100 == 0:
                        print(
                            f"  {i}/{len(by_co)} companies, {time.time() - t0:.0f}s",
                            flush=True,
                        )
        except WallCap:
            assert ckpt is not None
            print(
                f"wall-clock cap {a.wall_clock_s}s reached: {len(ckpt.done)} companies checkpointed in {ckpt.path}; "
                "rerun the same command to resume",
                flush=True,
            )
            return 3

    results.sort(
        key=lambda r: (
            r["stratum"],
            int(r["company_id"]),
            r["data_point"],
            r["period_end"],
        )
    )
    tallies, pooled = pa.tally(((r["stratum"], r["outcome"]) for r in results), sizes)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    if shard[1] > 1 and not a.merge_cells:
        shard_stem = f"{stem}-shard{shard[0]}of{shard[1]}"
        _write_cells(f"{shard_stem}-cells.csv", results)
        if ckpt is not None:
            ckpt.remove()
        print(
            f"shard {shard[0]}/{shard[1]}: {len(results)} cells -> {shard_stem}-cells.csv ({time.time() - t0:.0f}s)"
        )
        return 0
    _write_cells(f"{stem}-cells.csv", results)

    mism = [r for r in results if r["outcome"] == dck.AUTO_MISMATCH]
    causes = pa.group_causes((r["cause"], r) for r in mism)
    nr_methods = pa.group_causes(
        (r["method"], r) for r in results if r["outcome"] == dck.NEEDS_READ
    )
    L = [
        f"# Population audit {a.date}: measured error rate of shown cells",
        "",
        (
            f"Tool: `pipeline/scripts/population_audit.py` ({pa.AUDIT_VERSION}, checker {dck.CHECKER_VERSION}). "
            "Read-only; no SEC requests."
        ),
        "",
        "## Draw",
        "",
        f"- Seed: `{a.seed}`; requested n = {a.n}; drawn {drawn_here}; checked {len(results)}.",
        (
            f"- Frame: analytics.cell_display_state, display = SHOWN_VALUE with a recorded value: {pooled.population:,} cells, "
            f"{frame_cos:,} companies; frame sha256 `{sha}` (sorted `company_id|data_point|period_end|grain|stratum` lines)."
        ),
        f"- Frame gap (not drawn): {gap_cells:,} SHOWN_VALUE rows in {gap_cos} companies have no recorded value or badge.",
        (
            "- Strata: rank band (`doc/data-moat/team/top1000/universe_5000.csv`; companies not in it are `unranked`) x "
            "registry statement x badge class. Allocation `display_cert.allocate` (one per stratum, rest proportional)."
        ),
        "",
        "## Method",
        "",
        (
            "Each drawn cell goes through `display_cert.auto_check` / `draw_check.check_cell` against the cited filing's own "
            'facts in fsn.* (CERTIFICATION-METHOD-2026-11-16.md, "Automated draw checker"). The served value is '
            "`cell_display_state.value`; the claim (tag, and for a derived cell its parts when its source values sum to the "
            "shown value in one filing) comes from the canonical_fact row the cell shows. AUTO_MISMATCH counts as an error; "
            "NEEDS_READ is counted separately and never as a match. Error rate = mismatches / (matches + mismatches). Bounds "
            "are one-sided 95%: Clopper-Pearson (exact) and Wilson; the last bound counts every NEEDS_READ as an error. The "
            "bar is the 2026-11-29 cohort amendment: pooled 95% upper bound <= 1.5%. The amendment's second condition (a drawn "
            "cell per company per family) is a certification condition, not met or claimed by a population sample."
        ),
        "",
        "## Result",
        "",
        HEAD,
        _row(pooled),
        "",
        f"Stratum-weighted error rate: {_pct(pa.weighted_rate(tallies))}.",
        "",
        "### By rank band",
        "",
        HEAD,
        *[_row(t) for t in pa.roll_up(tallies, 1)],
        "",
        "### By badge class",
        "",
        HEAD,
        *[_row(t) for t in pa.roll_up(tallies, 0)],
        "",
        "### By rank band and statement",
        "",
        HEAD,
        *[_row(t) for t in pa.roll_up(tallies, 2)],
        "",
        "### Every stratum",
        "",
        HEAD,
        *[_row(t) for t in tallies],
        "",
        "## Mismatches by first cause class (machine)",
        "",
        *[f"- {c}: {n}" for c, n in causes],
        "",
        "## NEEDS_READ by checker method",
        "",
        *[f"- {c}: {n}" for c, n in nr_methods],
        "",
        "## Every mismatch",
        "",
        "| ticker | company_id | data point | period end | served | filing | accession | method | cause | detail |",
        "|---|---:|---|---|---:|---:|---|---|---|---|",
        *[
            f"| {r['ticker']} | {r['company_id']} | {r['data_point']} | {r['period_end']} | {r['shown_value']} "
            f"| {r['filing_value']} | {r['accession']} | {r['method']} | {r['cause']} | "
            + r["detail"].replace("|", "/").replace("\n", " ")[:300]
            + " |"
            for r in sorted(
                mism,
                key=lambda r: (
                    r["cause"],
                    r["ticker"],
                    r["data_point"],
                    r["period_end"],
                ),
            )
        ],
        "",
        f"Cells: `{Path(f'{stem}-cells.csv').name}`. Run time {time.time() - t0:.0f}s.",
        "",
    ]
    Path(f"{stem}.md").write_text("\n".join(L))
    if ckpt is not None:
        ckpt.remove()
    print(
        f"drawn {pooled.drawn} match {pooled.match} mismatch {pooled.mismatch} needs_read {pooled.needs_read} "
        f"rate {_pct(pooled.rate)} cp95 {_pct(pooled.upper_cp)} wilson95 {_pct(pooled.upper_wilson)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
