"""THE rule of "certified", shared by the report headline (orchestrator/cohort.certification_count), the flow's
certified guard (mapper/certified_guard), the coverage summary's verifier_certified column (mapper/top100_coverage, which
the canary reads) and the daily drill's pick. Read-only and import-light: the report job has only DATABASE_URL.

A company's certificate stands when its latest approvals/registry.csv verdict is PASS, its LATEST certificate in
analytics.display_cell_certificate (newest certified_at, as registry_check reads it) exists, and the first 12 characters
of that certificate's sample hash equal those of the registry row's coverage_sha256. Older sample hashes are left out: a
re-certification leaves the replaced certificate's rows invalidated for good. Withdrawal is per cell: only a cell of the
standing certificate that is not invalidated is still certified. A company with a shown cell its certificate does not
cover (registry_check.uncovered_cells) is partial too; the cells it does cover stay held.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .registry_check import latest_registry, read_registry, uncovered_cells

SHA_PREFIX = 12

_LATEST_CERTIFICATE_SQL = """
with latest as (
    select distinct on (company_id) company_id, sample_hash
    from analytics.display_cell_certificate
    where company_id = any(%s)
    order by company_id, certified_at desc, id desc
)
select d.company_id, d.sample_hash, d.data_point, d.fiscal_year, d.grain, d.invalidated_at is null
from analytics.display_cell_certificate d
join latest l on l.company_id = d.company_id and l.sample_hash = d.sample_hash
"""


@dataclass(frozen=True)
class CertState:
    # "certified" (no cell invalidated) | "partial" (some) | "withdrawn" (all) | "unloaded" (no matching certificate)
    state: str
    # (data_point, fiscal_year) of the annual cells still certified, keyed as the certified coverage file is
    held: frozenset[tuple[str, str]] = frozenset()


def pass_coverage(registry: Path) -> dict[str, str]:
    """ticker (upper case) -> coverage_sha256 of its latest registry row, for those whose latest row is PASS. A missing
    file: empty."""
    if not registry.exists():
        return {}
    return {
        ticker: (row.get("coverage_sha256") or "").strip()
        for ticker, row in latest_registry(read_registry(registry)).items()
        if row["verdict"].strip().upper() == "PASS"
    }


def certificate_states(
    conn, coverage: dict[int, str], uncovered: frozenset[int] = frozenset()
) -> dict[int, CertState]:
    """coverage: company_id -> coverage_sha256 of its latest PASS row. One CertState per company asked for. uncovered:
    the company ids with a shown cell the certificate does not cover."""
    cells: dict[int, list[tuple]] = {}
    for company_id, *cell in conn.execute(
        _LATEST_CERTIFICATE_SQL, (list(coverage),)
    ).fetchall():
        cells.setdefault(company_id, []).append(tuple(cell))
    out: dict[int, CertState] = {}
    for company_id, sha in coverage.items():
        rows = cells.get(company_id)
        # a sha shorter than the prefix names no certificate
        if (
            not rows
            or len(sha) < SHA_PREFIX
            or rows[0][0][:SHA_PREFIX] != sha[:SHA_PREFIX]
        ):
            out[company_id] = CertState("unloaded")
            continue
        valid = [r for r in rows if r[4]]
        state = (
            "withdrawn"
            if not valid
            else "certified"
            if len(valid) == len(rows) and company_id not in uncovered
            else "partial"
        )
        # a quarter row (grain Q) shares (data_point, fiscal_year) with the annual cell and does not hold it
        held = frozenset((r[1], str(r[2])) for r in valid if r[3] != "Q")
        out[company_id] = CertState(state, held)
    return out


def company_states(
    conn, tickers: Mapping[int, str], registry: Path
) -> dict[int, CertState]:
    """tickers: company_id -> ticker. One CertState per company whose latest registry row is PASS (any other company is
    absent): its certificate rows in the database, and the uncovered shown cells of its latest regression file."""
    coverage = pass_coverage(registry)
    passed = {
        cid: ticker
        for cid, t in tickers.items()
        if (ticker := (t or "").upper()) in coverage
    }
    regressions = registry.parent / "regressions"
    return certificate_states(
        conn,
        {cid: coverage[t] for cid, t in passed.items()},
        frozenset(
            cid
            for cid, t in passed.items()
            if uncovered_cells(regressions, t, coverage[t])
        ),
    )
