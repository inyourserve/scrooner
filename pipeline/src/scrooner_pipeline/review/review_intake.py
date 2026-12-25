"""Reviewer Desk intake and status sync (pipeline side of migration 0151).

  python -m scrooner_pipeline.review.review_intake --since-id N [--company-ids 1,2] [--dry-run] [--max-minutes 20]
  python -m scrooner_pipeline.review.review_intake --sync [--company-ids 1,2] [--dry-run]

Intake reads review.change (desk writes) and appends review.change_status (this module writes), one connection, own
statement_timeout and wall-clock cap, batched inserts. Every change is checked against the FILING through the normal
path; a reviewer's word never becomes a value:
  value_wrong     the filing's FSN value of the line's tag at the cell's period (filer's scale and sign) is compared with
                  the reviewer's reading and with what we served -> confirmed_wrong / proof_failed / needs_human
  mapping_change  a company `override` row goes to rules/inbox/review-desk.csv, the backtest runs for that company
                  -> rule_proposed / proof_failed; an unmap, an unknown data point or an existing rule -> needs_human
  new_field       needs_human (a template/registry decision) with the filing line as evidence
  withdraw        withdrawn (and the target withdrawn, its unaccepted inbox rule removed)
A change with a `supersedes` target also marks the target superseded. Idempotent: live/superseded/withdrawn are final;
proof_failed/needs_human/confirmed_wrong/rule_proposed with the same intake version are not rewritten.
--sync: for open changes (confirmed_wrong, rule_proposed) writes `live` when analytics.shown_cell serves the expected value
PROVEN (for a mapping change also only after the rule is in rules/company.csv); a rule rejected in STATUS.csv ->
needs_human. Never writes outside review.change_status and the inbox file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from scrooner_pipeline.review import decide as D
from scrooner_pipeline.review import rules_inbox as RI

FINAL = {"live", "superseded", "withdrawn"}
VERSIONED_FINAL = {"proof_failed", "needs_human", "confirmed_wrong", "rule_proposed"}
OPEN_FOR_SYNC = ("confirmed_wrong", "rule_proposed")
STATUS_COLS = "(change_id, status, detail, filing_value, new_value, rule_id, proof_id, cell_state, produced_by, versions)"


@dataclass
class Out:
    change_id: int
    status: str
    detail: str
    filing_value: Decimal | None = None
    new_value: Decimal | None = None
    rule_id: str | None = None
    proof_id: int | None = None
    cell_state: str | None = None
    produced_by: str = D.INTAKE_VERSION
    versions: dict | None = None

    def row(self) -> tuple:
        v = {"intake": D.INTAKE_VERSION, **(self.versions or {})}
        return (self.change_id, self.status, self.detail, self.filing_value, self.new_value, self.rule_id,
                self.proof_id, self.cell_state, self.produced_by, json.dumps(v))  # fmt: skip


def insert_status(conn, outs: list[Out]) -> None:
    if not outs:
        return
    with conn.cursor() as cur:
        cur.executemany(
            f"insert into review.change_status {STATUS_COLS} values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
            [o.row() for o in outs],
        )


def cols(cur) -> list[str]:
    return [d.name for d in cur.description]


def fetch_changes(
    conn, since_id: int, company_ids: list[int] | None, limit: int
) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.*, cur.status as cur_status, cur.versions as cur_versions
            from review.change c
            left join lateral (select s.status, s.versions from review.change_status s
                               where s.change_id = c.id order by s.id desc limit 1) cur on true
            where c.id > %s and (%s::bigint[] is null or c.company_id = any(%s))
            order by c.id limit %s
            """,
            (since_id, company_ids, company_ids, limit),
        )
        names = cols(cur)
        return [dict(zip(names, r)) for r in cur.fetchall()]


def current_status(conn, change_id: int) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "select status from review.change_status where change_id = %s order by id desc limit 1",
            (change_id,),
        )
        r = cur.fetchone()
        return r[0] if r else None


def needs_work(c: dict) -> bool:
    st = c["cur_status"]
    if st is None or st in ("received", "checking"):
        return True
    if st in FINAL:
        return False
    return (c["cur_versions"] or {}).get("intake") != D.INTAKE_VERSION and st in (
        "proof_failed",
        "needs_human",
    )


def shown_values(
    conn, company_id: int, data_points: list[str]
) -> dict[tuple[str, date, str], tuple]:
    with conn.cursor() as cur:
        cur.execute(
            "select data_point, period_end, grain, cell_state, value, proof_id, verdict from analytics.shown_cell"
            " where company_id = %s and data_point = any(%s)",
            (company_id, data_points),
        )
        return {(r[0], r[1], r[2]): r[3:] for r in cur.fetchall()}


def proof_line(conn, proof_id: int) -> tuple[str | None, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "select position_accession, position_tag from analytics.cell_proof where id = %s",
            (proof_id,),
        )
        r = cur.fetchone()
        return (r[0], r[1]) if r else (None, None)


def where_text(c: dict) -> str:
    return " ".join(
        str(x) for x in (c.get("data_point"), c.get("period_end"), c.get("grain")) if x
    )


def handle(
    c: dict, conn, structures: dict, backtester, rules_dir: Path, today: str, dry: bool
) -> list[Out]:
    """Final (and `checking`) status rows for one change. Pure apart from reads and the inbox file (skipped on dry run)."""
    cid, kind = c["id"], c["kind"]
    if kind == "withdraw":
        return [
            Out(
                cid,
                "withdrawn",
                "Withdrawn at your request; nothing further will be checked or changed for this item.",
            )
        ]

    acc, tag = c["accession"], c["tag"]
    if (not acc or not (tag or c["fsn_line"] is not None)) and c["served_proof_id"]:
        pacc, ptag = proof_line(conn, c["served_proof_id"])
        acc, tag = acc or pacc, tag or ptag
    s = structures.get(acc) if acc else None
    line = D.find_line(s, c["fsn_report"], c["fsn_line"], tag) if s else None
    label = f"{c['ticker'] or c['cik'] or c['company_id']} {acc or 'no accession'}"

    if kind == "new_field":
        ev = (
            f"line {line.tag} (report {line.report}, line {line.line}, {line.stmt})"
            if line
            else "no filing line was given or found"
        )
        return [
            Out(
                cid,
                "needs_human",
                f"A new field is a template and registry decision the data team makes; evidence: {ev} in {label}.",
            )
        ]

    if s is None or acc is None:
        return [
            Out(
                cid,
                "needs_human",
                "The change names no filing the stored structure holds (accession missing or not loaded), so it cannot be checked by machine; the data team must locate the filing.",
            )
        ]

    if kind == "value_wrong":
        if not (c["data_point"] and c["period_end"] and c["grain"]):
            return [
                Out(
                    cid,
                    "needs_human",
                    "The change does not say which cell (data point, period and grain), so it cannot be checked by machine.",
                )
            ]
        served = c["served_value"]
        if served is None:
            sv = shown_values(conn, c["company_id"], [c["data_point"]]).get(
                (c["data_point"], c["period_end"], c["grain"])
            )
            served = sv[1] if sv and sv[0] == "value" else None
        values = (
            D.filing_values(s, line.tag, c["period_end"], c["grain"]) if line else []
        )
        d = D.decide_value_wrong(
            line=line,
            values=values,
            proposed=c["proposed_value"],
            served=served,
            where=where_text(c),
        )
        cell = {
            "data_point": c["data_point"],
            "period_end": str(c["period_end"]),
            "grain": c["grain"],
        }
        return [
            Out(
                cid,
                d.status,
                d.detail,
                d.filing_value,
                d.new_value,
                versions={"cell": cell},
            )
        ]

    # mapping_change
    if line is None:
        return [
            Out(
                cid,
                "proof_failed",
                f"The filing does not support this: {label} has no statement line {tag or ''} {c['fsn_report'] or ''}/{c['fsn_line'] or ''} in its stored structure.".replace(
                    "  ", " "
                ),
            )
        ]
    if not c["proposed_data_point"]:
        return [
            Out(
                cid,
                "needs_human",
                f"Unmapping line {line.tag} is not something a rule row can express; the data team decides how to retire the mapping.",
            )
        ]
    if c["proposed_data_point"] not in RI.known_data_points(rules_dir):
        return [
            Out(
                cid,
                "needs_human",
                f"{c['proposed_data_point']} is not a data point in the rule store; adding a data point is a template decision for the data team.",
            )
        ]
    ticker, cik = c["ticker"], (c["cik"] or s.cik).zfill(10)
    if not ticker:
        return [
            Out(
                cid,
                "needs_human",
                "The change has no ticker, which the company rule needs; resubmit with the company.",
            )
        ]
    ov = RI.store_overrides(rules_dir).get((cik, line.tag)) or RI.store_overrides(
        rules_dir
    ).get((cik.zfill(10), line.tag))
    if ov and ov[0] == c["proposed_data_point"]:
        return [
            Out(
                cid,
                "needs_human",
                f"Rule {ov[1]} already maps {line.tag} to {ov[0]}, so the mapping is not the cause; the data team must trace why the cell still differs.",
                rule_id=ov[1],
            )
        ]
    rid = D.company_rule_id(ticker, line.tag)
    existing = RI.inbox_status(rid, rules_dir)
    version = RI.next_version(rid, rules_dir)
    row = RI.build_row(
        rule_id=rid, version=version, data_point=c["proposed_data_point"], ticker=ticker, cik=cik, tag=line.tag,
        stmt=line.stmt, evidence=f"{acc} {line.stmt} report {line.report} line {line.line} \"{line.label}\" (reviewer {c['reviewer']})",
        desk_item_id=c["desk_item_id"], reviewer=c["reviewer"], today=today,
        finding=f"{ticker} {c['data_point'] or ''} {c['period_end'] or ''} (Reviewer Desk {c['desk_item_id']})".replace("  ", " "),
    )  # fmt: skip
    # one open proposal per desk item: reuse its version on a re-run instead of bumping it
    mine = [
        r
        for r in RI._read(rules_dir / "inbox" / RI.INBOX_FILE)
        if r["proposed_by"] == f"review:{c['desk_item_id']}" and r["rule_id"] == rid
    ]
    if mine:
        row["version"] = mine[-1]["version"]
        version = int(row["version"])
    bt = backtester.run(row, ticker)
    period = c["period_end"] or s.period
    grain = c["grain"] or ("FY" if s.form.startswith("10-K") else None)
    vals = D.filing_values(s, line.tag, period, grain) if period and grain else []
    expected = None
    if len({v.value for v in vals}) == 1:
        expected = -vals[0].value if line.negating else vals[0].value
    if not bt.ok:
        return [
            Out(
                cid,
                "proof_failed",
                f"The proposed mapping of {line.tag} to {c['proposed_data_point']} fails the backtest: {bt.detail}.",
                rule_id=rid,
                filing_value=expected,
            )
        ]
    if not bt.applied:
        return [
            Out(
                cid,
                "needs_human",
                f"The proposed mapping of {line.tag} to {c['proposed_data_point']} passes the backtest but does not take "
                f"effect: {bt.applied_detail}. A data-team reader decides whether a rule change is needed.",
                rule_id=rid,
                filing_value=expected,
            )
        ]
    if not dry:
        RI.append_row(row, rules_dir)
    cell = {
        "data_point": c["proposed_data_point"],
        "period_end": str(period) if period else None,
        "grain": grain,
    }
    note = (
        f" (a rejected earlier proposal of this rule exists: {existing[1]})"
        if existing and existing[0].startswith("rejected")
        else ""
    )
    return [Out(cid, "rule_proposed", f"Rule {rid} v{version} maps {line.tag} to {c['proposed_data_point']}; {bt.detail}. It goes live once the data team accepts it and the cell proves{note}.",
                new_value=expected, filing_value=expected, rule_id=rid, versions={"cell": cell, "rule_version": version})]  # fmt: skip


def run_intake(conn, *, since_id: int, company_ids: list[int] | None, dry_run: bool, max_seconds: float, backtester,
               rules_dir: Path = RI.RULES_DIR, today: str | None = None, limit: int = 5000, loader=None) -> dict[str, int]:  # fmt: skip
    from scrooner_pipeline.proof.fsn_db import load_filings

    loader = loader or load_filings
    today = today or date.today().isoformat()
    t0 = time.monotonic()
    changes = [
        c for c in fetch_changes(conn, since_id, company_ids, limit) if needs_work(c)
    ]
    counts: dict[str, int] = defaultdict(int)
    by_company: dict[int, list[dict]] = defaultdict(list)
    for c in changes:
        by_company[c["company_id"]].append(c)
    for company_id, group in by_company.items():
        if time.monotonic() - t0 > max_seconds:
            counts["deferred_wall_clock"] += len(group)
            continue
        accs = {c["accession"] for c in group if c["accession"]}
        for c in group:  # a change that names only a served proof: take its accession from the proof row (indexed by pk)
            if not c["accession"] and c["served_proof_id"]:
                a, _ = proof_line(conn, c["served_proof_id"])
                if a:
                    accs.add(a)
        structures = loader(conn, accs) if accs else {}
        outs: list[Out] = []
        for c in group:
            if time.monotonic() - t0 > max_seconds:
                counts["deferred_wall_clock"] += 1
                continue
            first: list[Out] = (
                [
                    Out(
                        c["id"],
                        "received",
                        "Seen by the pipeline; checking against the filing.",
                    )
                ]
                if c["cur_status"] is None
                else []
            )
            if c["supersedes"]:
                tgt = current_status(conn, c["supersedes"])
                if tgt not in FINAL:
                    word = "withdrawn" if c["kind"] == "withdraw" else "superseded"
                    first.append(
                        Out(
                            c["supersedes"],
                            word,
                            f"{'Withdrawn' if word == 'withdrawn' else 'Replaced by a newer revision'} (desk item {c['desk_item_id']}).",
                            versions={"by": c["id"]},
                        )
                    )
                    if not dry_run:
                        with conn.cursor() as cur:
                            cur.execute(
                                "select desk_item_id from review.change where id = %s",
                                (c["supersedes"],),
                            )
                            RI.remove_proposed_by(cur.fetchone()[0], rules_dir)
            if c["kind"] == "mapping_change" and not dry_run:
                first.append(
                    Out(
                        c["id"],
                        "checking",
                        "Running the backtest for the proposed mapping.",
                    )
                )
                insert_status(conn, first)
                conn.commit()
                first = []
            res = handle(c, conn, structures, backtester, rules_dir, today, dry_run)
            for o in first + res:
                counts[o.status] += 1
                if dry_run:
                    print(f"[dry-run] change {o.change_id} -> {o.status}: {o.detail}")
            outs += first + res
        if not dry_run:
            insert_status(conn, outs)
            conn.commit()
    return dict(counts)


def run_sync(conn, *, company_ids: list[int] | None, dry_run: bool, rules_dir: Path = RI.RULES_DIR, limit: int = 5000) -> dict[str, int]:  # fmt: skip
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.*, cur.status as cur_status, cur.versions as cur_versions, cur.new_value as cur_new_value,
                   cur.rule_id as cur_rule_id
            from review.change c
            join lateral (select s.status, s.versions, s.new_value, s.rule_id from review.change_status s
                          where s.change_id = c.id order by s.id desc limit 1) cur on true
            where cur.status = any(%s) and (%s::bigint[] is null or c.company_id = any(%s))
            order by c.id limit %s
            """,
            (list(OPEN_FOR_SYNC), company_ids, company_ids, limit),
        )
        names = cols(cur)
        open_ = [dict(zip(names, r)) for r in cur.fetchall()]
    counts: dict[str, int] = defaultdict(int)
    by_company: dict[int, list[dict]] = defaultdict(list)
    for c in open_:
        by_company[c["company_id"]].append(c)
    outs: list[Out] = []
    for company_id, group in by_company.items():
        cells = [(c, (c["cur_versions"] or {}).get("cell") or {}) for c in group]
        dps: list[str] = sorted(
            {str(cell["data_point"]) for _, cell in cells if cell.get("data_point")}
        )
        shown = shown_values(conn, company_id, dps) if dps else {}
        for c, cell in cells:
            rid = c["cur_rule_id"]
            if c["cur_status"] == "rule_proposed" and rid:
                ver = int((c["cur_versions"] or {}).get("rule_version") or 1)
                st = RI.inbox_status(rid, rules_dir)
                if not RI.store_has(rid, ver, rules_dir):
                    if st and st[0].startswith("rejected"):
                        outs.append(
                            Out(
                                c["id"],
                                "needs_human",
                                f"The data team rejected rule {rid} in the rules inbox ({st[1] or 'no note'}); it needs a different fix.",
                                rule_id=rid,
                                produced_by=D.SYNC_VERSION,
                            )
                        )
                        counts["needs_human"] += 1
                    else:
                        counts["waiting_rule_acceptance"] += 1
                    continue
            if (
                not (
                    cell.get("data_point")
                    and cell.get("period_end")
                    and cell.get("grain")
                )
                or c["cur_new_value"] is None
            ):
                counts["no_cell_to_watch"] += 1
                continue
            hit = shown.get(
                (
                    cell["data_point"],
                    date.fromisoformat(cell["period_end"]),
                    cell["grain"],
                )
            )
            if (
                not hit
                or hit[0] != "value"
                or hit[1] != c["cur_new_value"]
                or hit[3] != "PROVEN"
            ):
                counts["not_yet"] += 1
                continue
            outs.append(Out(c["id"], "live", f"Live: {cell['data_point']} {cell['period_end']} now shows {D.money(hit[1])}, proven against the filing.",
                            new_value=hit[1], rule_id=rid, proof_id=hit[2], cell_state="value", produced_by=D.SYNC_VERSION))  # fmt: skip
            counts["live"] += 1
    for o in outs:
        o.versions = {**(o.versions or {}), "sync": D.SYNC_VERSION}
        if dry_run:
            print(f"[dry-run] change {o.change_id} -> {o.status}: {o.detail}")
    if not dry_run:
        insert_status(conn, outs)
        conn.commit()
    return dict(counts)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    p.add_argument("--since-id", type=int, default=0)
    p.add_argument("--company-ids", help="comma separated core.company ids")
    p.add_argument("--sync", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-minutes", type=float, default=20.0)
    p.add_argument("--statement-timeout", default="60s")
    a = p.parse_args(argv)
    if not a.db_url:
        print("DATABASE_URL or --db-url required", file=sys.stderr)
        return 2
    ids = [int(x) for x in a.company_ids.split(",") if x] if a.company_ids else None
    import psycopg

    from scrooner_pipeline.common.config import with_keepalives
    from scrooner_pipeline.review.backtest_gate import SubprocessBacktester

    with psycopg.connect(with_keepalives(a.db_url)) as conn:
        conn.execute(f"set statement_timeout = '{a.statement_timeout}'")
        conn.commit()
        if a.sync:
            counts = run_sync(conn, company_ids=ids, dry_run=a.dry_run)
        else:
            counts = run_intake(conn, since_id=a.since_id, company_ids=ids, dry_run=a.dry_run,
                                max_seconds=a.max_minutes * 60, backtester=SubprocessBacktester())  # fmt: skip
    print(
        f"review {'sync' if a.sync else 'intake'}{' (dry run)' if a.dry_run else ''}: {json.dumps(counts, sort_keys=True)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
