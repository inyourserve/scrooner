"""The ONE way a company leaves the universe (ruling 2026-12-27). Membership is sticky: nothing else removes a member, and
a missing market cap never does. A company is eligible when it is no longer an active filer: core.company.status is
'delisted' (company_master/status.py: a Form 15 confirmed to cover common stock, no 10-K/10-Q after it), or it has filed no
periodic report for 15 months. A raw Form 15 or Form 25 is not used (each also covers single debt or preferred classes),
and nothing stored says a company was acquired.

`retire` does, for one company: (a) withdraws its certificate with certification/recheck.withdraw_certificates and records
the registry verdict RETIRED, so the weekly re-check no longer exports it; (b) closes its queued work items and open dead
letters (planner.retire_excluded); (c) sets core.company.status, the only inactive marker there is, writes the retirement
ledger beside the rank source and marks its row `excluded`. No served row is deleted or blanked.

  python -m scrooner_pipeline.orchestrator.retirement                      # list who is eligible (read-only)
  python -m scrooner_pipeline.orchestrator.retirement --cik 0000000000     # what retiring them would do (writes nothing)
  ... --cik 0000000000 --apply --approver NAME    # PRODUCTION WRITE: needs the founder's typed words; in no workflow
"""

from __future__ import annotations

import csv
import shutil
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import exception_queue as eq
from scrooner_pipeline.certification import recheck as rc
from scrooner_pipeline.certification import registry_check

from . import planner
from .universe import read_csv, retired_ids

RANK_SOURCE = "doc/data-moat/team/top1000/universe_5000.csv"
LEDGER = "doc/data-moat/team/top1000/retired.csv"
LEDGER_HEADER = "company_id,cik,ticker,reason,evidence,retired_on,approver".split(",")
QUIET_MONTHS = 15
# an amendment is a filing too: a company that still amends is left in (membership errs towards staying)
REPORT_FORMS = tuple(
    f + a
    for f in ("10-K", "10-KT", "10-Q", "10-QT", "20-F", "40-F")
    for a in ("", "/A")
)
# core.filing older than this against `as_of` is a stalled ingest, under which every company looks quiet
FRESH_DAYS = 30
CHUNK = 500
QUEUED = ("pending", "retry_wait", "blocked_on_ingest", "blocked_on_resolver")


@dataclass(frozen=True)
class Candidate:
    company_id: int
    cik: str
    ticker: str
    reason: str  # "delisted" | "no_periodic_report"
    evidence: str


class Refused(RuntimeError):
    pass


def months_before(day: date, months: int) -> date:
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    first_of_next = date(y + (m == 11), (m + 1) % 12 + 1, 1)
    return date(y, m + 1, min(day.day, (first_of_next - timedelta(days=1)).day))


def verdict(
    status: str | None, status_as_of: date | None, latest: date | None, as_of: date
) -> tuple[str, str] | None:
    """Pure. (reason, evidence) when a company may be retired, else None. `latest`: its newest periodic report. A company
    with none on record was never seen filing: not retired."""
    if status == "delisted" and not (latest and status_as_of and latest > status_as_of):
        return "delisted", f"core.company.status=delisted as of {status_as_of}"
    if latest and latest < months_before(as_of, QUIET_MONTHS):
        return "no_periodic_report", f"last periodic report filed {latest}"
    return None


def eligible(
    conn: Any, members: Iterable[Mapping[str, str]], as_of: date
) -> list[Candidate]:
    """The members that meet the retirement test today. Read-only."""
    from scrooner_pipeline.company_master import status as company_status

    who = {
        int(m["company_id"]): m
        for m in members
        if (m.get("company_id") or "").isdigit()
    }
    newest = conn.execute(
        "select max(filing_date) from core.filing where form = any(%s) and filing_date <= %s",
        (list(REPORT_FORMS), as_of),
    ).fetchone()[0]
    if newest is None or (as_of - newest).days > FRESH_DAYS:
        raise Refused(
            f"newest periodic filing in core.filing is {newest}: the ingest is behind, nobody can be called quiet"
        )
    ids, forms, out = sorted(who), list(REPORT_FORMS), []
    for i in range(0, len(ids), CHUNK):
        batch = ids[i : i + CHUNK]
        latest = dict(
            conn.execute(
                company_status._LATEST_FILING_DATES_WITH_REGISTRANTS_SQL,
                (batch, forms, batch, forms),
            ).fetchall()
        )
        for cid, filed in conn.execute(
            "select company_id, max(filed) from fsn.filing where company_id = any(%s) and form = any(%s) group by 1",
            (batch, forms),
        ).fetchall():
            latest[cid] = max(filter(None, (latest.get(cid), filed)), default=None)
        for cid, cik, ticker, status, status_as_of in conn.execute(
            "select id, cik, primary_ticker, status, status_as_of from core.company where id = any(%s) order by id",
            (batch,),
        ).fetchall():
            found = verdict(status, status_as_of, latest.get(cid), as_of)
            if found:
                tk = (who[cid].get("ticker") or ticker or "").strip().upper()
                out.append(Candidate(cid, cik, tk, *found))
    return out


def _withdraw(
    conn: Any, c: Candidate, sha: str, as_of: date, apply: bool, root: Path
) -> int:
    """Certification withdrawal through the existing function, which reads a regression file for the ticker: write one in
    its format (scope company) and call it. Dry run: on a copy of the approvals files. Commits (apply) or rolls back."""
    with tempfile.TemporaryDirectory() as tmp:
        base = root if apply else Path(tmp)
        if not apply:
            (base / eq.REGISTRY).parent.mkdir(parents=True)
            shutil.copy(root / eq.REGISTRY, base / eq.REGISTRY)
            if (root / eq.REGRESSIONS).is_dir():
                shutil.copytree(root / eq.REGRESSIONS, base / eq.REGRESSIONS)
        entry = base / eq.REGRESSIONS / f"{c.ticker}-{as_of.isoformat()}.md"
        if entry.exists():
            raise Refused(f"{entry.name} already exists: retry on another day")
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(
            "\n".join(
                [
                    f"# Certificate withdrawn: {c.ticker} retired, {as_of}",
                    "",
                    f"Written by orchestrator/retirement.py, not by the weekly re-check: {c.evidence}.",
                    "",
                    f"- certified coverage sha256: `{sha}`",
                    "- current coverage sha256: `none (company retired)`",
                    "- withdrawal scope: `company`",
                    f"- withdrawal reason: `company_retired` ({c.reason})",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        try:
            return rc.withdraw_certificates(conn, [c.ticker], apply, base)[c.ticker]
        except BaseException:
            entry.unlink(missing_ok=True)
            raise


def _mark_rank_row(path: Path, company_id: int, note: str) -> None:
    text = path.read_bytes()
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        rows, fields = list(reader), list(reader.fieldnames or ())
    for r in rows:
        if r["company_id"] == str(company_id):
            r["excluded"] = note
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(
            fh, fields, lineterminator="\r\n" if b"\r\n" in text else "\n"
        )
        w.writeheader()
        w.writerows(rows)


def retire(
    conn: Any,
    company_id: int,
    *,
    as_of: date,
    root: Path = eq.ROOT,
    apply: bool = False,
    approver: str = "",
) -> dict[str, Any]:
    """Retire one member, or (apply False) say what that would do. `conn` must not be autocommit: the database part is one
    transaction. Files (regression entry, registry, ledger, rank row) are written for the caller to commit."""
    if apply and not approver.strip():
        raise Refused("--apply needs --approver")
    if conn.autocommit:
        raise Refused("retire needs a transaction, not an autocommit connection")
    ranks, ledger = root / RANK_SOURCE, root / LEDGER
    members = [r for r in read_csv(ranks) if r["company_id"] == str(company_id)]
    if not members or company_id in retired_ids(ledger):
        raise Refused(f"company {company_id} is not a current member of {RANK_SOURCE}")
    found = eligible(conn, members, as_of)
    if not found:
        raise Refused(
            f"company {company_id} is still an active filer: not eligible to retire"
        )
    c = found[0]
    reason = f"retired: {c.reason} ({c.evidence})"

    registry = root / eq.REGISTRY
    row = registry_check.latest_registry(dc._read_rows(registry)).get(c.ticker)
    certified = bool(row) and row["verdict"].strip().upper() == "PASS"
    valid = conn.execute(
        "select count(*) from analytics.display_cell_certificate where company_id = %s and invalidated_at is null",
        (company_id,),
    ).fetchone()[0]
    if valid and not certified:
        raise Refused(
            f"{c.ticker}: {valid} valid certificate cells but no PASS registry row: withdraw_certificates needs one"
        )
    counts = {
        status: n
        for status, n in conn.execute(
            "select status, count(*) from ops.work_item where cik = %s and status = any(%s) group by 1",
            (c.cik, [*QUEUED, "running"]),
        ).fetchall()
    }
    if counts.get("running"):
        raise Refused(f"{c.ticker}: a work item is running; retire after it ends")
    letters = conn.execute(
        "select count(*) from ops.work_dead_letter where cik = %s and resolved_at is null",
        (c.cik,),
    ).fetchone()[0]
    new_status = "delisted" if c.reason == "delisted" else "stale"
    report = {
        "company_id": company_id,
        "ticker": c.ticker,
        "reason": reason,
        "certified": certified,
        "work_items_closed": sum(counts.values()),
        "dead_letters_resolved": letters,
        "company_status": new_status,
        "certificate_cells_withdrawn": 0,
        "applied": apply,
    }
    try:
        if apply:
            planner.retire_excluded(conn, {c.cik: reason})
            conn.execute(
                "update core.company set status = %s, status_as_of = %s, status_reason = %s where id = %s",
                (new_status, as_of, reason[:200], company_id),
            )
        if (
            certified
        ):  # last: it ends the transaction (commit, or rollback in a dry run)
            report["certificate_cells_withdrawn"] = _withdraw(
                conn,
                c,
                row["coverage_sha256"].strip(),
                as_of,
                apply,
                root,
            )
        elif apply:
            conn.commit()
        else:
            conn.rollback()
    except BaseException:
        conn.rollback()
        raise
    if apply:
        if certified:
            dc.record_verdict(
                registry,
                {
                    **row,
                    "date": as_of.isoformat(),
                    "verdict": "RETIRED",
                    "approver": approver,
                },
            )
        fresh = not ledger.exists()
        with ledger.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, LEDGER_HEADER, lineterminator="\n")
            if fresh:
                w.writeheader()
            w.writerow(
                dict(
                    zip(
                        LEDGER_HEADER,
                        (
                            company_id,
                            c.cik,
                            c.ticker,
                            c.reason,
                            c.evidence,
                            as_of,
                            approver,
                        ),
                    )
                )
            )
        _mark_rank_row(ranks, company_id, f"retired: {c.reason} {as_of}")
    return report


def main(argv: list[str] | None = None) -> None:
    import argparse

    from scrooner_pipeline.db.connection import get_connection

    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--cik",
        action="append",
        default=[],
        help="retire this member (dry run without --apply)",
    )
    ap.add_argument(
        "--apply", action="store_true", help="PRODUCTION WRITE (founder's typed words)"
    )
    ap.add_argument("--approver", default="")
    ap.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    ap.add_argument("--root", type=Path, default=eq.ROOT)
    a = ap.parse_args(argv)
    if a.apply and not a.cik:
        ap.error("--apply needs --cik: there is no bulk retirement")
    with get_connection() as conn:
        conn.execute("set statement_timeout = '25s'")
        if not a.apply:
            conn.execute("set default_transaction_read_only = on")
        conn.commit()
        gone = retired_ids(a.root / LEDGER)
        members = [
            r
            for r in read_csv(a.root / RANK_SOURCE)
            if (r.get("company_id") or "").isdigit()
            and int(r["company_id"]) not in gone
        ]
        if not a.cik:
            found = eligible(conn, members, a.as_of)
            for c in found:
                print(f"{c.cik} {c.ticker} {c.reason}: {c.evidence}")
            print(f"{len(found)} of {len(members)} members eligible to retire")
            return
        by_cik = {r["cik"].zfill(10): int(r["company_id"]) for r in members}
        for cik in a.cik:
            if cik.zfill(10) not in by_cik:
                raise SystemExit(f"cik {cik} is not a current member")
            try:
                out = retire(
                    conn,
                    by_cik[cik.zfill(10)],
                    as_of=a.as_of,
                    root=a.root,
                    apply=a.apply,
                    approver=a.approver,
                )
            except Refused as exc:
                raise SystemExit(str(exc)) from exc
            print(("retired " if a.apply else "WOULD retire (dry run) ") + str(out))


if __name__ == "__main__":
    main()
