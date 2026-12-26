"""Regression guard for CERTIFIED companies and the before-image restore the flow uses to hold them.

certified-guard: the new coverage rows of a company are compared with its certified coverage file, keyed
(data_point, fiscal_year), for the cells whose certificate still stands (certification/cert_state.py): a withdrawn cell
may change. A held cell (class PROVEN / REASON / DERIVED) regresses when it is missing from the
new rows, leaves those classes, or its shown_value changes. The regression report carries the cause (class,
reason_code, reason, proof checks).

restore_before_image: puts exactly one company's rows back from a tagmap-plan before-image directory
(canonical_fact, cell_blank_reason, slot_protected_cell csv.gz): in ONE transaction, delete the company's current
rows of the three tables and insert the image rows (original ids), batched through a temp table. Dry run (rolled
back) unless apply. company_value_owner is not part of the image and is left as is. Idempotent. With `cells` only the
rows of those annual cells are replaced (the guard's hold of the regressed held cells: a withdrawn cell keeps its new
value). This restores data rows only; nothing here touches a certificate. With `after_dir` (the company's rows as the
run left them) only the rows the run changed and nobody has changed since are put back: a row another writer wrote after
that snapshot is kept and counted as `kept_newer`.
"""

from __future__ import annotations

import csv
import gzip
from collections.abc import Collection
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg

from scrooner_pipeline.certification.cert_state import (
    certificate_states,
    pass_coverage,
)
from scrooner_pipeline.certification.display_cert import quarter_grain_of
from scrooner_pipeline.common.verifier_verdicts import CERT_REGISTRY

OK_CLASSES = ("PROVEN", "REASON", "DERIVED")
REPORT_COLUMNS = [
    "data_point",
    "fiscal_year",
    "period_end",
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


def held_cells(
    conn: psycopg.Connection, company_id: int, registry: Path | None = None
) -> frozenset[tuple[str, str]]:
    """(data_point, fiscal_year) of the company's cells the guard holds: those of its standing certificate that are not
    withdrawn (cert_state, the rule of the report headline). Empty without a latest PASS, without a certificate matching
    it, or with every cell withdrawn. A certificate md alone is not enough (MSFT canary false hold 2026-12-05)."""
    row = conn.execute(
        "select primary_ticker from core.company where id = %s", (company_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"no company {company_id}")  # the flow fails closed
    coverage = pass_coverage(registry or CERT_REGISTRY).get((row[0] or "").upper())
    if coverage is None:
        return frozenset()
    return certificate_states(conn, {company_id: coverage})[company_id].held


def is_certified(
    conn: psycopg.Connection, company_id: int, registry: Path | None = None
) -> bool:
    """True when the guard holds at least one cell of the company."""
    return bool(held_cells(conn, company_id, registry))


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
                "period_end": c.get("period_end", ""),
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
    company_id: int,
    certified_csv: Path,
    coverage_csv: Path,
    report: Path | None,
    held: frozenset[tuple[str, str]],
) -> list[dict[str, str]]:
    """held: held_cells(); only those keys of the certified file are compared."""
    certified = _read(certified_csv, company_id)
    regs = compare(
        {k: v for k, v in certified.items() if k in held},
        _read(coverage_csv, company_id),
    )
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


def report_cells(report: Path) -> list[tuple[str, date]]:
    """(data_point, period_end) of every cell of a regression report. An empty report or period_end raises."""
    with report.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise ValueError(f"{report}: no regressed cell")
    return [(r["data_point"], date.fromisoformat(r["period_end"])) for r in rows]


def _cell_names(data_point: str) -> set[str]:
    """The stored names of a data point: the concepts the export serves it from, and the data point itself (blank
    reasons)."""
    from scrooner_pipeline.mapper.docmap_loader import served_concept
    from scrooner_pipeline.mapper.top100_coverage import candidates

    return {data_point, served_concept(data_point, set()), *candidates(data_point)}


# the rows of a table that belong to the cells in _scope (name, end_date): annual periods only
_SCOPE_FACT = """ and exists (select 1 from _scope s
   join analytics.canonical_concept c on c.name = s.name
   join core.period p on p.end_date = s.end_date and p.fiscal_period = 'FY'
   where c.id = {t}.canonical_concept_id and p.id = {t}.period_id)"""
_SCOPE_REASON = """ and exists (select 1 from _scope s where s.name = {t}.data_point_name
   and s.end_date = {t}.period_end and {t}.period_grain in ('FY', 'I'))"""


# the identity of a row when the before image, the run's after image and the current table are compared
_ROW_KEYS = {
    "canonical_fact": ("canonical_concept_id", "period_id"),
    "cell_blank_reason": ("id",),
    "slot_protected_cell": ("canonical_concept_id", "period_id"),
}
# per key the run changed (before and after differ): is the current row still the run's (`ours`), and does it differ
# from the before row
_CHANGED_SQL = """create temp table _changed_{table} on commit drop as
with b as (select {keys}, to_jsonb(t) as j from _bi_{table} t where company_id = %(co)s{scope}),
     a as (select {keys}, to_jsonb(t) as j from _ai_{table} t where company_id = %(co)s{scope}),
     c as (select {keys}, to_jsonb(t) as j from analytics.{table} t where company_id = %(co)s{scope}),
     d as (select {keys}, b.j as bj, a.j as aj from b full join a using ({keys}) where b.j is distinct from a.j)
select {keys}, c.j is not distinct from d.aj as ours, c.j is distinct from d.bj as differs
from d left join c using ({keys})"""
_OURS = """ and exists (select 1 from _changed_{table} k where k.ours and {match})"""


def _stage(
    conn: psycopg.Connection, image_dir: Path, prefix: str
) -> dict[str, tuple[str, str]]:
    """The image's three tables copied into temp tables `<prefix><table>`: table -> (temp table, column list)."""
    staged: dict[str, tuple[str, str]] = {}
    for table, fname in BEFORE_TABLES:
        path = image_dir / fname
        with gzip.open(path, "rt") as fh:
            header = fh.readline().strip()
        tmp = prefix + table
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
    return staged


def restore_before_image(
    conn: psycopg.Connection,
    company_id: int,
    image_dir: Path,
    *,
    apply: bool,
    keep_source_kind: bool = False,
    cells: Collection[tuple[str, date]] | None = None,
    after_dir: Path | None = None,
) -> dict[str, Any]:
    """One transaction: the company's rows of the three tables are replaced by the image's rows of that company.

    `keep_source_kind` (the certified guard's hold, scripts/top100_flow.sh): the guard holds certified VALUES, not the way
    an unchanged value is sourced. A cell the image stores under a stated family and the replaced rows hold with the SAME
    value under another source keeps the new source (family and citations); otherwise the restored row asks the proof
    for a stated quote the resolver no longer has and the certified cell goes OPEN (BMY accounts_receivable). A plain
    rollback leaves this off: exact rows."""
    staged = _stage(conn, image_dir, "_bi_")
    if after_dir is not None:
        _stage(conn, after_dir, "_ai_")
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
            scope = dict.fromkeys((t for t, _ in BEFORE_TABLES), "")
            if cells is not None:
                conn.execute(
                    "create temp table _scope (name text, end_date date) on commit drop"
                )
                pairs = [(n, end) for dp, end in cells for n in _cell_names(dp)]
                conn.execute(
                    "insert into _scope select * from unnest(%s::text[], %s::date[])",
                    ([n for n, _ in pairs], [e for _, e in pairs]),
                )
                scope = {
                    t: _SCOPE_REASON if t == "cell_blank_reason" else _SCOPE_FACT
                    for t, _ in BEFORE_TABLES
                }
            if after_dir is not None:
                for table, _ in BEFORE_TABLES:
                    keys = _ROW_KEYS[table]
                    conn.execute(
                        _CHANGED_SQL.format(
                            table=table,
                            keys=", ".join(keys),
                            scope=scope[table].format(t="t"),
                        ),
                        {"co": company_id},
                    )
                    counts[f"{table}.kept_newer"] = conn.execute(
                        f"select count(*) from _changed_{table} where not ours and differs"
                    ).fetchone()[0]
                    scope[table] += _OURS.format(
                        table=table,
                        match=" and ".join(f"k.{c} = {{t}}.{c}" for c in keys),
                    )
            for table, _ in BEFORE_TABLES:
                counts[f"{table}.deleted"] = conn.execute(
                    f"delete from analytics.{table} t where company_id = %s"
                    + scope[table].format(t="t"),
                    (company_id,),
                ).rowcount
            for table, _ in BEFORE_TABLES:
                tmp, header = staged[table]
                overriding = (
                    "" if table == "slot_protected_cell" else " overriding system value"
                )
                counts[f"{table}.restored"] = conn.execute(
                    f"insert into analytics.{table} ({header}){overriding} "
                    f"select {header} from {tmp} t where company_id = %s"
                    + scope[table].format(t="t"),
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
