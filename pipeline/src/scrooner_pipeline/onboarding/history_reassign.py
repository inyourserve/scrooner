"""Bring one source CIK in line with the reviewed history config: delete the core.company_history_source rows the
CSV no longer has, and move the CIK's stored fsn.filing / fsn.value rows to the company whose window holds each
filing's period. Default is a DRY RUN in a read-only transaction; --apply writes (founder's approval needed).

It never touches analytics.*: served cells change only when the two companies are resolved again. The report lists
the served cells that cite a moved filing, and whether the losing company's own filings print the same value.

Usage: python -m scrooner_pipeline.onboarding.history_reassign company_history_sources.csv --source-cik 0000029915
       [--apply --before DIR]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path

from scrooner_pipeline.fsn_store.load import history_owner
from scrooner_pipeline.onboarding.history_apply import cross_company_overlaps

# canonical_fact cells of the losing companies citing a value of a moved filing; per cited value, what the latest
# accepted filing the company keeps prints for the same tag, date, duration, unit, dimension and co-registrant
_CELLS = """
with mv as materialized (
    select id, company_id, tag_id, ddate, qtrs, uom, dim_id, coreg, value from fsn.value
    where filing_id = any(%(ids)s)),
src as materialized (
    select cf.id cell_id, cf.company_id, cc.name concept, p.end_date, p.fiscal_period, mv.value,
           mv.tag_id, mv.ddate, mv.qtrs, mv.uom, mv.dim_id, mv.coreg
    from analytics.canonical_fact cf
    join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
    join core.period p on p.id = cf.period_id
    cross join lateral unnest(cf.source_value_ids) u(i)
    join mv on mv.id = u.i
    where cf.company_id = any(%(losers)s)),
own as materialized (
    select distinct on (f2.company_id, v2.tag_id, v2.ddate, v2.qtrs, v2.uom, v2.dim_id, v2.coreg)
           f2.company_id, v2.tag_id, v2.ddate, v2.qtrs, v2.uom, v2.dim_id, v2.coreg, v2.value
    from fsn.filing f2 join fsn.value v2 on v2.filing_id = f2.id
    where f2.company_id = any(%(losers)s) and f2.id <> all(%(ids)s) and v2.tag_id in (select tag_id from src)
    order by f2.company_id, v2.tag_id, v2.ddate, v2.qtrs, v2.uom, v2.dim_id, v2.coreg, f2.accepted desc, v2.iprx)
select s.cell_id, s.company_id, s.concept, s.end_date, s.fiscal_period,
       case when bool_or(o.value is null) then 'not_printed_in_own_filings'
            when bool_or(o.value <> s.value) then 'own_filing_prints_other_value'
            else 'own_filing_prints_same_value' end
from src s
left join own o using (company_id, tag_id, ddate, qtrs, uom, dim_id, coreg)
group by 1, 2, 3, 4, 5
"""


def plan(conn, rows: list[dict], source_cik: str) -> dict:
    """Read-only: what --apply would delete and move, and the served cells that cite a moved filing."""
    cfg = {
        (int(r["company_id"]), r["valid_from"], r["valid_to"])
        for r in rows
        if r["source_cik"] == source_cik and r["relation"] == "predecessor"
    }
    if not cfg:
        raise SystemExit(f"ABORT: the config names no owner of {source_cik}")
    clashes = cross_company_overlaps(rows)
    if clashes:
        raise SystemExit("ABORT: config overlaps:\n  " + "\n  ".join(clashes))
    if conn.execute(
        "select 1 from core.company where cik = %s", (source_cik,)
    ).fetchone():
        raise SystemExit(
            f"ABORT: {source_cik} is itself a company; its filings are its own"
        )
    live = {
        (c, str(f), str(t))
        for c, f, t in conn.execute(
            "select company_id, valid_from, valid_to from core.company_history_source "
            "where source_cik = %s and relation = 'predecessor'",
            (source_cik,),
        ).fetchall()
    }
    if cfg - live:
        raise SystemExit(
            f"ABORT: config rows not in the database (apply history first): {sorted(cfg - live)}"
        )
    windows = {
        source_cik: [
            (str(c), f.replace("-", ""), t.replace("-", "")) for c, f, t in cfg
        ]
    }
    moves, unowned = [], []
    for fid, acc, cid, form, period in conn.execute(
        "select id, accession, company_id, form, to_char(period, 'YYYYMMDD') from fsn.filing "
        "where cik = %s order by period, accession",
        (source_cik,),
    ).fetchall():
        owner = history_owner(windows, source_cik, period or "")
        if owner is None:
            unowned.append(acc)
        elif int(owner) != cid:
            moves.append(
                {
                    "id": fid,
                    "accession": acc,
                    "form": form,
                    "period": period,
                    "from": cid,
                    "to": int(owner),
                }
            )
    ids = [m["id"] for m in moves]
    losers = sorted({m["from"] for m in moves})
    cells = conn.execute(_CELLS, {"ids": ids, "losers": losers}).fetchall()
    n_values = conn.execute(
        "select count(*) from fsn.value where filing_id = any(%s)", (ids,)
    ).fetchone()[0]
    accs = [m["accession"] for m in moves]
    display = conn.execute(
        "select company_id, display, count(*) from analytics.cell_display_state "
        "where company_id = any(%s) and evidence_accession = any(%s) group by 1, 2 order by 1, 2",
        (sorted({m["from"] for m in moves} | {m["to"] for m in moves}), accs),
    ).fetchall()
    shown = conn.execute(
        "select company_id, data_point, period_end::text, grain, value::text, evidence_accession "
        "from analytics.cell_display_state where company_id = any(%s) and evidence_accession = any(%s) "
        "and display = 'SHOWN_VALUE' order by 1, 2, 3",
        (losers, accs),
    ).fetchall()
    # keys the loser serves from a moved filing and the gaining company has no canonical_fact row for
    gains = 0
    for loser, gainer in sorted({(m["from"], m["to"]) for m in moves}):
        gains += conn.execute(
            "select count(*) from analytics.canonical_fact a where a.id = any(%s) and a.company_id = %s "
            "and not exists (select 1 from analytics.canonical_fact b where b.company_id = %s "
            "and b.canonical_concept_id = a.canonical_concept_id and b.period_id in "
            "(select p2.id from core.period p1 join core.period p2 on p2.company_id = %s "
            " and p2.end_date = p1.end_date and p2.fiscal_period = p1.fiscal_period where p1.id = a.period_id))",
            ([c[0] for c in cells], loser, gainer, gainer),
        ).fetchone()[0]
    return {
        "source_cik": source_cik,
        "history_rows_to_delete": sorted(live - cfg),
        "filings_to_move": moves,
        "filings_outside_every_window": unowned,
        "values_to_move": n_values,
        "canonical_cells_citing_moved_filings": {
            f"company {c}: {k}": n
            for (c, k), n in sorted(Counter((c[1], c[5]) for c in cells).items())
        },
        "cells": [
            {
                "company_id": c[1],
                "concept": c[2],
                "period_end": str(c[3]),
                "fp": c[4],
                "own_filings": c[5],
            }
            for c in sorted(cells, key=lambda c: (c[1], c[2], c[3]))
        ],
        "display_cells_citing_moved_filings": {
            f"company {c}: {d}": n for c, d, n in display
        },
        "shown_cells_of_losing_company": [list(s) for s in shown],
        "gainer_keys_without_a_row": gains,
    }


def apply(conn, report: dict, before: Path) -> None:
    """Writes the plan in the caller's transaction, after saving the before-image."""
    before.mkdir(parents=True, exist_ok=True)
    cik = report["source_cik"]
    history = conn.execute(
        "select to_jsonb(h) from core.company_history_source h where source_cik = %s",
        (cik,),
    ).fetchall()
    (before / f"history_before_{cik}.json").write_text(
        json.dumps(
            {"history": [h[0] for h in history], "filings": report["filings_to_move"]},
            indent=1,
        )
    )
    for cid, valid_from, _ in report["history_rows_to_delete"]:
        n = conn.execute(
            "delete from core.company_history_source where company_id = %s and source_cik = %s "
            "and valid_from = %s and relation = 'predecessor'",
            (cid, cik, valid_from),
        ).rowcount
        if n != 1:
            raise RuntimeError(f"history delete for company {cid} touched {n} rows")
    for owner in sorted({m["to"] for m in report["filings_to_move"]}):
        ids = [m["id"] for m in report["filings_to_move"] if m["to"] == owner]
        n = conn.execute(
            "update fsn.filing set company_id = %s where id = any(%s)", (owner, ids)
        ).rowcount
        if n != len(ids):
            raise RuntimeError(f"filing update touched {n} rows, expected {len(ids)}")
        conn.execute(
            "update fsn.value set company_id = %s where filing_id = any(%s)",
            (owner, ids),
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_path")
    ap.add_argument("--source-cik", required=True)
    ap.add_argument(
        "--apply", action="store_true", help="write (default: dry run, read-only)"
    )
    ap.add_argument(
        "--before",
        type=Path,
        help="directory for the before-image (required with --apply)",
    )
    ap.add_argument("--report", type=Path, help="write the full plan JSON here")
    a = ap.parse_args(argv)
    if a.apply and not a.before:
        ap.error("--apply needs --before")
    with open(a.csv_path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    import psycopg

    url = os.environ.get("SCROONER_DATABASE_URL") or os.environ["DATABASE_URL"]
    with psycopg.connect(url) as conn:
        conn.read_only = not a.apply
        conn.execute("set statement_timeout = '2min'")
        conn.execute("set lock_timeout = '5s'")
        report = plan(conn, rows, a.source_cik)
        if a.apply:
            apply(conn, report, a.before)
            conn.commit()
        else:
            conn.rollback()
    if a.report:
        a.report.write_text(json.dumps(report, indent=1, default=str))
    summary = {
        k: v
        for k, v in report.items()
        if k not in ("cells", "filings_to_move", "shown_cells_of_losing_company")
    }
    summary["filings_to_move"] = dict(
        Counter(f"{m['from']} -> {m['to']}" for m in report["filings_to_move"])
    )
    summary["shown_cells_of_losing_company"] = len(
        report["shown_cells_of_losing_company"]
    )
    print(
        f"history_reassign [{'apply' if a.apply else 'dry run, read-only'}]: {json.dumps(summary, default=str)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
