"""READ-ONLY end-to-end comparison: what `scrooner-proof run --write` would leave in analytics.cell_proof, per company.

Proves each company with this tree's code (the steps of proof/runner.run), scopes the write (runner.scope_proofs) and
compares with the stored rows. Never writes. Two inputs for fsn.filing_check:

  stored     the rows in the database now (what a proof-only job reads: pipeline-orchestrator-reprove)
  refreshed  the current checker's rows, computed in memory: what `python -m scrooner_pipeline.fsn_store.checks
             --company-ids <ids> --apply` would store (scripts/top100_flow.sh runs it before its proof steps)

Not simulated: the flow's tagmap-plan and era-guard steps (they change served values), and the SQL reads of
fsn.filing_check in common/authority.py, which see the stored rows in both modes.

Run from the pipeline directory (it holds .env and .cache/fsn), PYTHONPATH naming the tree under test:

  PYTHONPATH=<tree>/pipeline/src .venv/bin/python <tree>/pipeline/scripts/proof_rewrite_compare.py
"""

from __future__ import annotations

import argparse
import os
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

# the flow's rule flag (scripts/top100_flow.sh)
os.environ.setdefault("SCROONER_RULES_ENABLED", "company_tag_map.select@1")


def refreshed_checks(conn, company_id: int):
    from scrooner_pipeline.fsn_store.checks import filing_check_rows
    from scrooner_pipeline.proof.identities import CheckRow, apply_face_gaps_if_any

    out = defaultdict(list)
    for fid, acc in conn.execute(
        "select id, accession from fsn.filing where company_id = %s", (company_id,)
    ).fetchall():
        for r in filing_check_rows(conn, fid)[0]:
            _f, stmt, ddate, qtrs, check_id, ok, lhs, rhs, tol, detail = r
            kids = tuple(str(k[0]) for k in ((detail or {}).get("children") or []) if k)
            d = lambda x: None if x is None else Decimal(x)  # noqa: E731
            out[(acc, ddate, int(qtrs))].append(
                CheckRow(stmt, check_id, bool(ok), d(lhs), d(rhs), d(tol), kids)
            )
    checks = dict(out)
    apply_face_gaps_if_any(conn, checks)
    return checks


def compare(conn, company_id: int, cik: str, cache, mode: str) -> None:
    from scrooner_pipeline.proof import identities, runner, shown

    original = shown.load_filing_checks
    if mode == "refreshed":
        checks = refreshed_checks(conn, company_id)
        shown.load_filing_checks = lambda _conn, _cid: checks
    else:
        checks = identities.load_filing_checks(conn, company_id)
    try:
        proofs = runner.prove_company(conn, company_id, cache)
    finally:
        shown.load_filing_checks = original
    structures = {a: s for by in cache.loaded.values() for a, s in by.items()}
    runner.apply_absent_parts(proofs, structures)
    runner.apply_identities(
        proofs,
        runner.load_printed(conn, company_id, runner.HISTORY_FLOOR),
        structures,
        checks,
    )
    runner.apply_perimeter(
        proofs, structures, resolver_flags=runner.resolver_debt_flags(cik)
    )
    runner.apply_derived_parts(proofs, structures)
    written, stamps, kept, why = runner.scope_proofs(conn, company_id, proofs)

    def key(p):
        s = p.shown
        return (s.data_point_name, s.period_grain, s.period_start, s.period_end)

    stored = {
        tuple(r[:4]): (r[4], r[5], r[6])
        for r in conn.execute(
            "select data_point_name, period_grain, period_start, period_end, verdict, reason_code, shown_value "
            "from analytics.cell_proof where company_id = %s and basis = 'latest' and rule_id = %s "
            "and period_end >= %s",
            (company_id, runner.RULE_ID, runner.HISTORY_FLOOR),
        ).fetchall()
    }
    by_key = {key(p): p for p in proofs}
    changed = {key(p) for p in written}
    after = {
        k: (p.verdict, p.reason_code) if k in changed else stored[k][:2]
        for k, p in by_key.items()
    }
    before = {k: stored[k][:2] for k in by_key if k in stored}
    # rows of cells no longer served: purge_unserved deletes PROVEN and UNCHECKED, keeps DISAGREE and NOT_PRESENTED
    unserved = [v[:2] for k, v in stored.items() if k not in by_key]
    retained = [v for v in unserved if v[0] in ("DISAGREE", "NOT_PRESENTED")]

    def summary(rows) -> str:
        rows = list(rows)
        v = Counter(r[0] for r in rows)
        fa = sum(r[1] == "filer_arithmetic_fails" for r in rows)
        return (
            f"PROVEN {v['PROVEN']} DISAGREE {v['DISAGREE']} UNCHECKED {v['UNCHECKED']} "
            f"NOT_PRESENTED {v['NOT_PRESENTED']} filer_arithmetic_fails {fa}"
        )

    print(f"== CIK {cik} checks={mode}: served cells {len(proofs)}")
    print(f"   rows rewritten {len(written)} stamped {len(stamps)} kept {kept}")
    print("   served cells, stored : ", summary(before.values()))
    print("   served cells, after  : ", summary(after.values()))
    print("   all rows,     stored : ", summary(v[:2] for v in stored.values()))
    print("   all rows,     after  : ", summary([*after.values(), *retained]))
    lost = sorted(
        (k for k in before if before[k][0] == "PROVEN" and after[k][0] != "PROVEN"),
        key=str,
    )
    print(f"   PROVEN lost {len(lost)}")
    for k in lost:
        p = by_key[k]
        print(
            f"     {k[0]} {k[1]} {k[3]} shown {p.shown.value} (stored {stored[k][2]}) -> {after[k][0]} "
            f"{after[k][1]}: {(p.reason_text or '')[:170]}"
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ciks", default="0000874761,0001278021")
    ap.add_argument("--checks", choices=("stored", "refreshed", "both"), default="both")
    a = ap.parse_args()

    from scrooner_pipeline.db.connection import get_connection
    from scrooner_pipeline.proof import runner

    with get_connection() as conn:
        conn.autocommit = True
        conn.execute("set default_transaction_read_only = on")
        conn.execute("set statement_timeout = '5min'")
        cache = runner.StructureCache(Path(".cache/fsn"), conn, "db")
        for cik in a.ciks.split(","):
            cik = cik.strip().zfill(10)
            (company_id,) = conn.execute(
                "select id from core.company where cik = %s", (cik,)
            ).fetchone()
            cache.company = cik
            for mode in ("stored", "refreshed") if a.checks == "both" else (a.checks,):
                compare(conn, company_id, cik, cache, mode)


if __name__ == "__main__":
    main()
