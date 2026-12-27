"""Re-key a company to its successor registrant (doc 02, 2026-12-27; the XOM shape): a holding-company
reorganisation or conversion moves the listed shares to a new CIK. The company keeps its id (URL, certificates, cells);
`core.company.cik` becomes the new CIK and the old one becomes a 'predecessor' window in core.company_history_source.

Run it BEFORE identity ever runs on the new CIK (identity upserts a company by CIK, so it would create a second one).

The universe and shard files are part of the same step: the plan carries their diff, and `--apply` writes them in the
working tree (--repo-root) before the database transaction. It refuses, and writes nothing, when a file still carries
the old CIK after the rewrite or is otherwise stale against the database. Commit the file change with the apply:
scheduled jobs read main, not this working tree.

Default is a DRY RUN: prints every row and file line it would change and what follows, writes nothing. `--apply`
writes the files and then the database in one transaction and is a production write (founder's approval).

Usage: python -m scrooner_pipeline.onboarding.rekey --company-id 3388 --new-cik 0000000000 --new-name "..." \\
           --window-to 2026-09-30 --evidence "..." [--window-from 2014-01-01] [--apply --before DIR]
`--new-cik PENDING` is accepted for a dry run only, while the CIK is not yet known from stored data.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import json
import os
import sys
from datetime import date
from pathlib import Path

import psycopg

PENDING = "PENDING"
REPO_ROOT = Path(__file__).resolve().parents[4]
UNIVERSE_FILE = "doc/data-moat/team/top1000/universe_5000.csv"
# the files that name a company's CIK for the loader and certifier cohorts; every company is in the first
COHORT_FILES = (UNIVERSE_FILE, "doc/data-moat/team/top1000/shards.csv")
# tables that carry the company's own CIK beside its id and that nothing rebuilds: rewritten by --apply
REKEYED = ("analytics.company_tag_map",)
# rows the plan only reports: rebuilt by the next run of their job, or history that stays under the filer's CIK
REPORTED = {
    "analytics.company_screening_snapshot": (
        "company_id = %(id)s",
        "rebuilt by scrooner-screen build-snapshot",
    ),
    "fsn.company_load": ("company_id = %(id)s", "rewritten by the next FSN load"),
    "fsn.filing": (
        "company_id = %(id)s",
        "kept: cik is the filer of each filing (now the predecessor)",
    ),
    "core.filing": ("company_id = %(id)s", "kept"),
    "analytics.cell_display_state": ("company_id = %(id)s", "kept (company id)"),
    "analytics.display_cell_certificate": ("company_id = %(id)s", "kept (company id)"),
    "analytics.company_certification": ("company_id = %(id)s", "kept (company id)"),
    "ops.work_item": ("cik = %(old)s", "not rewritten: orchestrator history"),
    "ops.company_served_version": (
        "cik = %(old)s",
        "not rewritten: written again by the next serve",
    ),
}
FOLLOW_UPS = (
    "universe: commit and merge the file diff (files_diff); raw.company_universe needs the new CIK before the "
    "collector fetches it",
    "identity for BOTH CIKs (the old one routes only in-window filings), then update-status",
    "data-team/47-fsn-store/company_history_sources.csv: add the same predecessor row",
)


class Refused(RuntimeError):
    pass


def _read(path: Path) -> str:
    with path.open(newline="") as f:
        return f.read()


def _write(path: Path, text: str) -> None:
    with path.open("w", newline="") as f:
        f.write(text)


def _rows(text: str) -> list[tuple[int, str, dict[str, str]]]:
    """(line number, line, row) of a cohort CSV; one record per line."""
    lines = text.splitlines(keepends=True)
    header = next(csv.reader(lines[:1]))
    return [
        (n, line, dict(zip(header, next(csv.reader([line])))))
        for n, line in enumerate(lines[1:], start=1)
        if line.strip()
    ]


def rewrite_cik(text: str, company_id: int, old: str, new: str) -> str:
    """The same file with this company's rows moved from the old CIK to the new one; nothing else changes."""
    lines = text.splitlines(keepends=True)
    for n, line, row in _rows(text):
        if row["company_id"] == str(company_id) and row["cik"] == old:
            lines[n] = line.replace(f",{old},", f",{new},", 1)
    return "".join(lines)


def check_files(texts: dict[str, str], company_id: int, old: str, new: str) -> None:
    """Refused unless the files (after the rewrite) agree with the database as it will be after the re-key."""
    for name, text in texts.items():
        rows = [r for _, _, r in _rows(text)]
        for r in rows:
            mine = r["company_id"] == str(company_id)
            if r["cik"] == old:
                raise Refused(
                    f"{name} still carries the old cik {old} (company_id {r['company_id']}): a load of that "
                    "directory would follow"
                )
            if mine and r["cik"] != new:
                raise Refused(
                    f"{name} is stale: company {company_id} has cik {r['cik']}, the database has {old}"
                )
            if not mine and r["cik"] == new:
                raise Refused(
                    f"{name} is stale: cik {new} is listed under company_id {r['company_id']}"
                )
        if name == UNIVERSE_FILE and not any(
            r["company_id"] == str(company_id) for r in rows
        ):
            raise Refused(f"{name} is stale: company {company_id} is not listed")


def file_changes(
    repo_root: Path, company_id: int, old: str, new: str
) -> dict[str, tuple[str, str]]:
    """file -> (text now, text after). Refused when a file is missing or would be stale."""
    out = {}
    for name in COHORT_FILES:
        path = repo_root / name
        if not path.is_file():
            raise Refused(f"{path} not found: run from a working tree that has it")
        text = _read(path)
        out[name] = (text, rewrite_cik(text, company_id, old, new))
    check_files({k: v[1] for k, v in out.items()}, company_id, old, new)
    return out


def files_diff(changes: dict[str, tuple[str, str]]) -> str:
    return "".join(
        "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                f"a/{name}",
                f"b/{name}",
                n=0,
            )
        )
        for name, (before, after) in changes.items()
        if before != after
    )


def plan(
    conn: psycopg.Connection,
    company_id: int,
    new_cik: str,
    new_name: str,
    window_from: date,
    window_to: date,
    evidence: str,
    repo_root: Path = REPO_ROOT,
) -> dict:
    """Read-only. Refused when the re-key would merge or split companies, or the cohort files are stale."""
    if new_cik != PENDING and not (len(new_cik) == 10 and new_cik.isdigit()):
        raise Refused(f"--new-cik must be 10 digits or {PENDING}: {new_cik!r}")
    if window_from > window_to:
        raise Refused("window_from is after window_to")
    row = conn.execute(
        "select cik, company_name from core.company where id = %s", (company_id,)
    ).fetchone()
    if row is None:
        raise Refused(f"no core.company {company_id}")
    old_cik, old_name = row
    if old_cik == new_cik:
        raise Refused(f"company {company_id} already has cik {new_cik}")
    other = conn.execute(
        "select id from core.company where cik = %s", (new_cik,)
    ).fetchone()
    if other:
        raise Refused(
            f"cik {new_cik} already is company {other[0]}: a re-key would leave two companies for one registrant"
        )
    clash = conn.execute(
        "select company_id from core.company_history_source where source_cik = %s and relation = 'predecessor' "
        "and valid_from <= %s and valid_to >= %s",
        (old_cik, window_to, window_from),
    ).fetchall()
    if clash:
        raise Refused(
            f"cik {old_cik} already is a predecessor of {[c for (c,) in clash]}"
        )
    params = {"id": company_id, "old": old_cik}
    rekeyed = {
        t: conn.execute(
            f"select count(*) from {t} where company_id = %(id)s and cik = %(old)s",
            params,
        ).fetchone()[0]
        for t in REKEYED
    }
    reported = {
        t: {
            "rows": conn.execute(
                f"select count(*) from {t} where {w}", params
            ).fetchone()[0],
            "note": note,
        }
        for t, (w, note) in REPORTED.items()
    }
    changes = file_changes(repo_root, company_id, old_cik, new_cik)
    return {
        "company_id": company_id,
        "files_diff": files_diff(changes),
        "core.company": {
            "cik": [old_cik, new_cik],
            "company_name": [old_name, new_name],
        },
        "core.company_history_source (insert)": {
            "company_id": company_id,
            "source_cik": old_cik,
            "relation": "predecessor",
            "source_name": old_name,
            "valid_from": window_from.isoformat(),
            "valid_to": window_to.isoformat(),
            "reason": "history filed under the predecessor registrant; company re-keyed to the successor",
            "evidence": evidence,
        },
        "rows_to_rekey": rekeyed,
        "rows_reported_only": reported,
        "follow_ups": list(FOLLOW_UPS),
    }


def apply(
    conn: psycopg.Connection, report: dict, before: Path, repo_root: Path = REPO_ROOT
) -> None:
    """The cohort files, then one database transaction. The before image is written first; the files are put back
    when anything after their write fails."""
    old, new = report["core.company"]["cik"]
    if new == PENDING:
        raise Refused(f"--apply needs the real CIK, not {PENDING}")
    company_id = report["company_id"]
    changes = file_changes(repo_root, company_id, old, new)
    before.mkdir(parents=True, exist_ok=True)
    (before / f"rekey_before_{company_id}.json").write_text(
        json.dumps(report, indent=1)
    )
    h = report["core.company_history_source (insert)"]
    try:
        for name, (was, after) in changes.items():
            if was != after:
                _write(repo_root / name, after)
        # what is on disk now is what a job run from this tree would use
        check_files(
            {name: _read(repo_root / name) for name in changes}, company_id, old, new
        )
        with conn.transaction():
            conn.execute(
                "insert into core.company_history_source (company_id, source_cik, relation, source_name, "
                "valid_from, valid_to, reason, evidence) values (%(company_id)s, %(source_cik)s, %(relation)s, "
                "%(source_name)s, %(valid_from)s, %(valid_to)s, %(reason)s, %(evidence)s)",
                h,
            )
            changed = conn.execute(
                "update core.company set cik = %s, company_name = %s where id = %s and cik = %s",
                (new, report["core.company"]["company_name"][1], company_id, old),
            ).rowcount
            if changed != 1:
                raise Refused("core.company changed since the plan")
            for table in REKEYED:
                conn.execute(
                    f"update {table} set cik = %s where company_id = %s and cik = %s",
                    (new, company_id, old),
                )
    except BaseException:
        for name, (was, after) in changes.items():
            if was != after:
                _write(repo_root / name, was)
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--company-id", type=int, required=True)
    ap.add_argument("--new-cik", required=True)
    ap.add_argument("--new-name", required=True)
    ap.add_argument("--window-from", default="2014-01-01")
    ap.add_argument("--window-to", required=True)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--before", help="directory for the before image (--apply)")
    ap.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="working tree whose cohort files are changed",
    )
    a = ap.parse_args(argv)
    if a.apply and not a.before:
        ap.error("--apply needs --before")
    with psycopg.connect(
        os.environ.get("SCROONER_DATABASE_URL") or os.environ["DATABASE_URL"],
        autocommit=True,
    ) as conn:
        conn.execute("set statement_timeout = '25s'")
        conn.execute("set lock_timeout = '5s'")
        try:
            report = plan(
                conn,
                a.company_id,
                a.new_cik,
                a.new_name,
                date.fromisoformat(a.window_from),
                date.fromisoformat(a.window_to),
                a.evidence,
                Path(a.repo_root),
            )
            print(
                json.dumps(
                    {k: v for k, v in report.items() if k != "files_diff"}, indent=1
                )
            )
            print(report["files_diff"] or "no cohort file line changes")
            if a.apply:
                apply(conn, report, Path(a.before), Path(a.repo_root))
                print("APPLIED")
            else:
                print("DRY RUN: nothing written")
        except Refused as exc:
            print(f"ABORT: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
