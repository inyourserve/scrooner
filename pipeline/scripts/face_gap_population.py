"""READ-ONLY: how many fsn.filing_check columns the rule filer_calc_omits_face_line lifts, over every filing.

  PYTHONPATH=<tree>/pipeline/src python <tree>/pipeline/scripts/face_gap_population.py   (from pipeline/, for .env)

One query reads every failed L&SE calc row (a sequential scan of fsn.filing_check); apply_face_gaps of the tree under
test then judges them in batches of filings."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from scrooner_pipeline.db.connection import get_connection
from scrooner_pipeline.proof import identities as ids

FAILED = """
select f.accession, c.ddate, c.qtrs, c.stmt, c.check_id, c.lhs, c.rhs, c.tol, c.detail->'children'
from fsn.filing_check c join fsn.filing f on f.id = c.filing_id
where not c.ok and c.check_id like 'calc:LiabilitiesAndStockholdersEquity:%'
"""


def main() -> None:
    with get_connection() as conn:
        conn.autocommit = True
        conn.execute("set default_transaction_read_only = on")
        conn.execute("set statement_timeout = '20min'")
        checks: dict = defaultdict(list)
        fetched = conn.execute(FAILED).fetchall()
        for acc, dd, qtrs, stmt, check_id, lhs, rhs, tol, kids in fetched:
            d = [None if x is None else Decimal(x) for x in (lhs, rhs, tol)]
            tags = tuple(k[0] for k in (kids or []) if k)
            checks[(acc, dd, int(qtrs))].append(
                ids.CheckRow(stmt, check_id, False, *d, tags)
            )
        accessions = sorted({k[0] for k in checks})
        with conn.cursor() as cur:
            for i in range(0, len(accessions), 100):
                batch = set(accessions[i : i + 100])
                ids.apply_face_gaps(
                    cur, {k: v for k, v in checks.items() if k[0] in batch}
                )
    lifted = {
        k: [r.face_gap for r in v if r.face_gap]
        for k, v in checks.items()
        if any(r.face_gap for r in v)
    }
    print(
        f"failed L&SE calc rows {len(fetched)} in {len(accessions)} filings; "
        f"columns lifted {len(lifted)} in {len({k[0] for k in lifted})} filings"
    )
    for (acc, dd, qtrs), found in sorted(lifted.items()):
        print(acc, dd, qtrs, ",".join(sorted(found[0]["omitted_face_lines"])))


if __name__ == "__main__":
    main()
