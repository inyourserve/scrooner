"""Re-key a company to its successor registrant (doc 02, 2026-12-27; the XOM shape): a holding-company
reorganisation or conversion moves the listed shares to a new CIK. The company keeps its id (URL, certificates, cells);
`core.company.cik` becomes the new CIK and the old one becomes a 'predecessor' window in core.company_history_source.

Run it BEFORE identity ever runs on the new CIK (identity upserts a company by CIK, so it would create a second one).

Default is a DRY RUN: prints every row it would change and what follows, writes nothing. `--apply` writes in one
transaction and is a production write (founder's approval).

Usage: python -m scrooner_pipeline.onboarding.rekey --company-id 3388 --new-cik 0000000000 --new-name "..." \\
           --window-to 2026-09-30 --evidence "..." [--window-from 2014-01-01] [--apply --before DIR]
`--new-cik PENDING` is accepted for a dry run only, while the CIK is not yet known from stored data.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

import psycopg

PENDING = "PENDING"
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
    "universe: doc/data-moat/team/top1000/universe_5000.csv and shards.csv carry the old CIK for this company "
    "(repo change); raw.company_universe needs the new CIK before the collector fetches it",
    "identity for BOTH CIKs (the old one routes only in-window filings), then update-status",
    "data-team/47-fsn-store/company_history_sources.csv: add the same predecessor row",
)


class Refused(RuntimeError):
    pass


def plan(
    conn: psycopg.Connection,
    company_id: int,
    new_cik: str,
    new_name: str,
    window_from: date,
    window_to: date,
    evidence: str,
) -> dict:
    """Read-only. Refused when the re-key would merge or split companies."""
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
    return {
        "company_id": company_id,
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


def apply(conn: psycopg.Connection, report: dict, before: Path) -> None:
    """One transaction. The before image is written first."""
    old, new = report["core.company"]["cik"]
    if new == PENDING:
        raise Refused(f"--apply needs the real CIK, not {PENDING}")
    before.mkdir(parents=True, exist_ok=True)
    (before / f"rekey_before_{report['company_id']}.json").write_text(
        json.dumps(report, indent=1)
    )
    h = report["core.company_history_source (insert)"]
    with conn.transaction():
        conn.execute(
            "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, "
            "valid_to, reason, evidence) values (%(company_id)s, %(source_cik)s, %(relation)s, %(source_name)s, "
            "%(valid_from)s, %(valid_to)s, %(reason)s, %(evidence)s)",
            h,
        )
        changed = conn.execute(
            "update core.company set cik = %s, company_name = %s where id = %s and cik = %s",
            (new, report["core.company"]["company_name"][1], report["company_id"], old),
        ).rowcount
        if changed != 1:
            raise Refused("core.company changed since the plan")
        for table in REKEYED:
            conn.execute(
                f"update {table} set cik = %s where company_id = %s and cik = %s",
                (new, report["company_id"], old),
            )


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
            )
            print(json.dumps(report, indent=1))
            if a.apply:
                apply(conn, report, Path(a.before))
                print("APPLIED")
            else:
                print("DRY RUN: nothing written")
        except Refused as exc:
            print(f"ABORT: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
