"""Regression guard for CERTIFIED companies and the before-image restore the flow uses to hold them.

certified-guard: the new coverage rows of a company are compared with its certified coverage file, keyed
(data_point, fiscal_year). A certified cell (class PROVEN / REASON / DERIVED) regresses when it is missing from the
new rows, leaves those classes, or its shown_value changes. The regression report carries the cause (class,
reason_code, reason, proof checks).

restore_before_image: puts exactly one company's rows back from a tagmap-plan before-image directory
(canonical_fact, cell_blank_reason, slot_protected_cell csv.gz): in ONE transaction, delete the company's current
rows of the three tables and insert the image rows (original ids), batched through a temp table. Dry run (rolled
back) unless apply. company_value_owner is not part of the image and is left as is. Idempotent.
"""

from __future__ import annotations

import csv
import gzip
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg

from scrooner_pipeline.certification.display_cert import quarter_grain_of

OK_CLASSES = ("PROVEN", "REASON", "DERIVED")
REPORT_COLUMNS = [
    "data_point",
    "fiscal_year",
    "regression",
    "certified_class",
    "certified_value",
    "new_class",
    "new_value",
    "reason_code",
    "reason",
    "proof_verdict",
    "verdict",
    "evidence",
]
BEFORE_TABLES = (
    ("canonical_fact", "canonical_fact.csv.gz"),
    ("cell_blank_reason", "cell_blank_reason.csv.gz"),
    ("slot_protected_cell", "slot_protected_cell.csv.gz"),
)


def is_certified(ticker: str, registry: Path | None = None) -> bool:
    """The guard's one test of "certified": the company's LATEST approvals/registry.csv verdict is PASS, the same rule
    as the coverage summary's verifier_certified (top100_coverage.load_verifier_verdicts) and the canary's "certified".
    A certificate md alone is not enough: a superseded pre-registry certificate (MSFT-certificate-2026-11-14) or one
    whose latest registry verdict is FAIL (BA, MO) must not hold the company and restore its rows (canary 2026-12-05
    8a42f6a88e90: MSFT HELD_CERTIFIED while certified no -> no)."""
    from scrooner_pipeline.mapper.top100_coverage import (
        CERT_REGISTRY,
        load_verifier_verdicts,
    )

    return load_verifier_verdicts(registry or CERT_REGISTRY).get(ticker) == "PASS"


class _Rollback(Exception):
    pass


def _read(path: Path, company_id: int) -> dict[tuple[str, str], dict[str, str]]:
    out: dict[tuple[str, str], dict[str, str]] = {}
    with path.open(newline="") as fh:
        for r in csv.DictReader(fh):
            if r.get("company_id") and int(r["company_id"]) != company_id:
                continue
            if quarter_grain_of(r):
                continue  # the guard compares the annual export; a quarter row shares (data_point, fiscal_year)
            out[(r["data_point"], str(r["fiscal_year"]))] = r
    return out


def _same_value(a: str, b: str) -> bool:
    if a == b:
        return True
    try:
        return Decimal(a) == Decimal(b)
    except (InvalidOperation, ValueError):
        return False


def compare(certified: dict, new: dict) -> list[dict[str, str]]:
    regs: list[dict[str, str]] = []
    for key in sorted(certified):
        c = certified[key]
        if c.get("class") not in OK_CLASSES:
            continue
        n = new.get(key)
        kind = ""
        if n is None:
            kind = "missing"
        elif n.get("class") not in OK_CLASSES:
            kind = "class_left_ok"
        elif not _same_value(c.get("shown_value", ""), n.get("shown_value", "")):
            kind = "value_changed"
        if not kind:
            continue
        n = n or {}
        regs.append(
            {
                "data_point": key[0],
                "fiscal_year": key[1],
                "regression": kind,
                "certified_class": c.get("class", ""),
                "certified_value": c.get("shown_value", ""),
                "new_class": n.get("class", ""),
                "new_value": n.get("shown_value", ""),
                "reason_code": n.get("reason_code", ""),
                "reason": n.get("reason", ""),
                "proof_verdict": n.get("proof_verdict", ""),
                "verdict": n.get("verdict", ""),
                "evidence": n.get("evidence", ""),
            }
        )
    return regs


def guard(
    company_id: int, certified_csv: Path, coverage_csv: Path, report: Path | None
) -> list[dict[str, str]]:
    regs = compare(_read(certified_csv, company_id), _read(coverage_csv, company_id))
    if regs and report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=REPORT_COLUMNS)
            w.writeheader()
            w.writerows(regs)
    return regs


# families whose proof needs the current resolver row's own quote: a held company must not keep one the resolver dropped
STATED_FAMILIES = ("company_tag_map:stated_zero", "company_tag_map:text_stated")
_KEEP_SOURCE_KIND_SQL = """update analytics.canonical_fact f
   set family = n.family, source_fact_ids = n.source_fact_ids, source_value_ids = n.source_value_ids,
       rule_run_id = n.rule_run_id
  from _new_canonical_fact n
 where f.company_id = %s and n.company_id = f.company_id and n.canonical_concept_id = f.canonical_concept_id
   and n.period_id = f.period_id and n.value = f.value and f.family = any(%s) and n.family is distinct from f.family"""


def restore_before_image(
    conn: psycopg.Connection,
    company_id: int,
    image_dir: Path,
    *,
    apply: bool,
    keep_source_kind: bool = False,
) -> dict[str, Any]:
    """One transaction: the company's rows of the three tables are replaced by the image's rows of that company.

    `keep_source_kind` (the certified guard's hold, scripts/top100_flow.sh): the guard holds certified VALUES, not the way
    an unchanged value is sourced. A cell the image stores under a stated family and the replaced rows hold with the SAME
    value under another source keeps the new source (family and citations); otherwise the restored row asks the proof
    for a stated quote the resolver no longer has and the certified cell goes OPEN (BMY accounts_receivable). A plain
    rollback leaves this off: exact rows."""
    staged: dict[str, tuple[str, str]] = {}
    for table, fname in BEFORE_TABLES:
        path = image_dir / fname
        with gzip.open(path, "rt") as fh:
            header = fh.readline().strip()
        tmp = "_bi_" + table
        conn.execute(f"create temp table if not exists {tmp} (like analytics.{table})")
        conn.execute(f"truncate {tmp}")
        with (
            gzip.open(path, "rb") as fh,
            conn.cursor().copy(
                f"copy {tmp} ({header}) from stdin with csv header"
            ) as cp,
        ):
            while chunk := fh.read(1 << 20):
                cp.write(chunk)
        staged[table] = (tmp, header)
    conn.commit()
    counts: dict[str, int] = {}
    try:
        with conn.transaction():
            conn.execute("set local scrooner.writer = 'company_tag_map'")
            conn.execute("set local scrooner.slot_writer = 'on'")
            if keep_source_kind:
                conn.execute(
                    "create temp table _new_canonical_fact on commit drop as "
                    "select * from analytics.canonical_fact where company_id = %s",
                    (company_id,),
                )
            for table, _ in BEFORE_TABLES:
                counts[f"{table}.deleted"] = conn.execute(
                    f"delete from analytics.{table} where company_id = %s",
                    (company_id,),
                ).rowcount
            for table, _ in BEFORE_TABLES:
                tmp, header = staged[table]
                overriding = (
                    "" if table == "slot_protected_cell" else " overriding system value"
                )
                counts[f"{table}.restored"] = conn.execute(
                    f"insert into analytics.{table} ({header}){overriding} "
                    f"select {header} from {tmp} where company_id = %s",
                    (company_id,),
                ).rowcount
            if keep_source_kind:
                counts["canonical_fact.source_kept"] = conn.execute(
                    _KEEP_SOURCE_KIND_SQL, (company_id, list(STATED_FAMILIES))
                ).rowcount
            if not apply:
                raise _Rollback
    except _Rollback:
        pass
    return {"mode": "apply" if apply else "dry_run", "counts": counts}
