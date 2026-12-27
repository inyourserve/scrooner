"""Load one company directory into schema fsn (design §2), one transaction per company.

Idempotency key: (company_id, input_sha256, loader_commit) in fsn.company_load;
a match skips the company. Inside the transaction: statement_timeout 5 min,
upsert fsn.tag / fsn.dim, delete the company's filings (cascade), COPY the
filings, reports, lines, values and arcs, upsert company_load. A half-written
company is impossible; rerunning the same command resumes.

Co-registrant filings: a filing row belongs to its registrant (sub.cik). A
company directory may carry filings whose registrant is another company
(Entergy Arkansas holds Entergy's combined 10-K): those are inserted only
when absent (ON CONFLICT accession DO NOTHING) and never deleted by the
co-registrant's reload; fsn.filing.aciks keeps the link.

EDGAR-built filings (fsn_store.xbrl_fsn, the nightly incremental: fsn_set 'edgar:<date>') are
loaded with increment=True: per accession, never touching the company's other filings. An
accession already held from a SEC FSN set is left alone (the FSN set wins); an EDGAR build of the
same accession with the same src_sha256 is skipped; an older EDGAR build is replaced. A full
company reload (increment=False) keeps the EDGAR-built filings its directory does not carry, and
replaces those it does (the FSN set arrived: dedupe by accession).
"""

from __future__ import annotations

import json
import subprocess
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

import psycopg
import structlog

from scrooner_pipeline.common.cell_store import finish_rule_run, start_rule_run
from scrooner_pipeline.common.errors import safe_rollback
from scrooner_pipeline.common.replace_guard import assert_replace_keeps
from scrooner_pipeline.fsn_store.company_dir import NO_DIM, read

logger = structlog.get_logger()
RULE_ID = "fsn.store_load@1"
EDGAR_SET_PREFIX = "edgar:"
STATEMENT_TIMEOUT = "5min"


def _d8(s: str | None) -> date | None:
    if not s or len(s) < 8:
        return None
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace(" ", "T"))
    except ValueError:
        return None


def _num(s: str | None) -> Decimal | None:
    if s in (None, ""):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _int(s: str | None, default: int | None = None) -> int | None:
    try:
        return int(s) if s not in (None, "") else default
    except ValueError:
        return default


def _float(s: str | None) -> float | None:
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def _weight(negative: str | None) -> int:
    """FSN cal.negative is the arc weight itself (+1 / -1), mind entry 2026-10-31; '1' alone means +1."""
    try:
        return -1 if float(negative or "1") < 0 else 1
    except ValueError:
        return 1


def _git_commit() -> str:
    return (
        subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
        or "unknown"
    )


def already_loaded(
    conn: psycopg.Connection, company_id: int, input_sha256: str, loader_commit: str
) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from fsn.company_load where company_id = %s and input_sha256 = %s and loader_commit = %s",
            (company_id, input_sha256, loader_commit),
        )
        return cur.fetchone() is not None


def _copy(
    cur: psycopg.Cursor, table: str, cols: tuple[str, ...], rows: list[tuple]
) -> int:
    if not rows:
        return 0
    with cur.copy(f"copy {table} ({', '.join(cols)}) from stdin") as cp:
        for r in rows:
            cp.write_row(r)
    return len(rows)


# predecessor cik -> successor cik (whole history), or its core.company_history_source windows
# [(successor cik, from YYYYMMDD, to YYYYMMDD)]
Predecessors = dict[str, "str | list[tuple[str, str, str]]"]
WHOLE_HISTORY = ("00000000", "99999999")


def _windows(predecessors: Predecessors, cik: str) -> list[tuple[str, str, str]]:
    v = predecessors.get(cik) or []
    return [(v, *WHOLE_HISTORY)] if isinstance(v, str) else list(v)


def history_owner(predecessors: Predecessors, cik: str, period: str) -> str | None:
    """The successor cik whose window holds `period` (FSN sub.period) for a predecessor cik, or None.
    The window decides, never the order of the rows: two companies claiming one period is refused."""
    owners = {s for s, f, t in _windows(predecessors, cik) if f <= period <= t}
    if len(owners) > 1:
        raise ValueError(
            f"company_history_source: cik {cik} period {period} is claimed by {sorted(owners)}"
        )
    return next(iter(owners), None)


def after_predecessor_windows(
    predecessors: Predecessors, sub: dict[str, str], own_company_ciks: set[str]
) -> bool:
    """True for a predecessor's own filing whose period no window holds: a registrant that lives on as a subsidiary
    after a reorganisation (Navient LLC) files for itself, and that never loads under the successor. Compared by month
    (FSN rounds periods to month end). Not true when the successor is a co-registrant of the filing, when the filer
    has a company row of its own, or when the filer has no predecessor window at all."""
    cik = sub["cik"].zfill(10)
    windows = _windows(predecessors, cik)
    if not windows or cik in own_company_ciks:
        return False
    also = {c.zfill(10) for c in (sub.get("aciks") or "").split()}
    month = (sub.get("period") or "").strip()[:6]
    return not any(
        s in also or (month and f[:6] <= month <= t[:6]) for s, f, t in windows
    )


def drop_after_windows(
    conn: psycopg.Connection, predecessors: Predecessors, subs: dict[str, dict]
) -> int:
    """Removes from `subs` (accession -> sub row) the filings of after_predecessor_windows; returns how many."""
    with conn.cursor() as cur:
        cur.execute(
            "select cik from core.company where cik = any(%s)",
            (sorted({r["cik"].zfill(10) for r in subs.values()}),),
        )
        own = {r[0] for r in cur.fetchall()}
    dropped = [
        a for a, r in subs.items() if after_predecessor_windows(predecessors, r, own)
    ]
    for a in dropped:
        del subs[a]
    return len(dropped)


def _dir_cik(predecessors: Predecessors, cik: str) -> str:
    """The company a directory belongs to: its own cik, or the one successor of a predecessor cik."""
    owners = {s for s, _, _ in _windows(predecessors, cik)}
    return next(iter(owners)) if len(owners) == 1 else cik


def _replaced_by_full_load(
    cur, predecessors: Predecessors, company_id: int, dir_cik: str, subs: dict
) -> dict[str, date | None]:
    """accession -> period of the stored filings of `company_id` that a full load of directory `dir_cik` deletes
    to write again. A load owns what its directory carries, plus:
    - the company's own directory: every filing whose filer is not a configured predecessor of the company;
    - a predecessor's directory (the company was re-keyed away from dir_cik): the filings dir_cik filed for periods
      inside its window for this company. Never the successor's.
    An EDGAR-built filing the directory does not carry is never deleted (its FSN set has not arrived)."""
    cur.execute("select cik from core.company where id = %s", (company_id,))
    company_cik = cur.fetchone()[0]
    cur.execute(
        "select accession, cik, period, fsn_set from fsn.filing where company_id = %s",
        (company_id,),
    )
    out = {}
    for accession, filer, period, fsn_set in cur.fetchall():
        if accession not in subs:
            if fsn_set.startswith(EDGAR_SET_PREFIX):
                continue
            if dir_cik == company_cik:
                if any(s == company_cik for s, _, _ in _windows(predecessors, filer)):
                    continue
            else:
                month = f"{period:%Y%m}" if period else ""
                if filer != dir_cik or not any(
                    s == company_cik and month and f[:6] <= month <= t[:6]
                    for s, f, t in _windows(predecessors, dir_cik)
                ):
                    continue
        out[accession] = period
    return out


def load_company(
    conn: psycopg.Connection,
    company_dir: Path,
    *,
    loader_commit: str | None = None,
    run_id: str | None = None,
    force: bool = False,
    predecessors: Predecessors | None = None,
    increment: bool = False,
    bulk_missing: bool = False,
) -> dict[str, Any]:
    """Load one companies/<cik>/ directory. Returns the row counts written (or {"skipped": True}).
    predecessors: predecessor cik -> successor cik (a registrant reorganised into a new holding
    company: XOM 0000034088 -> 0002115436); its filings load under the successor's company.
    increment: the directory holds EDGAR-built filings only (module docstring).
    bulk_missing (with increment): the directory is built from SEC FSN bulk sets (fsn_store.shard); only accessions
    the store holds in no set are inserted, every held accession is left alone (insert-only, nothing deleted)."""
    predecessors = predecessors or {}
    loader_commit = loader_commit or _git_commit()
    data = read(company_dir)
    m = data["manifest"]
    cik = m["cik"]
    with conn.cursor() as cur:
        cur.execute(
            "select id from core.company where cik = %s",
            (_dir_cik(predecessors, cik),),
        )
        row = cur.fetchone()
    if row is None:
        raise LookupError(f"no core.company for cik {cik}")
    company_id = row[0]
    if (
        not increment
        and not force
        and already_loaded(conn, company_id, m["input_sha256"], loader_commit)
    ):
        logger.info(
            "fsn_load.skip_already_loaded", cik=cik, input_sha256=m["input_sha256"][:16]
        )
        return {"cik": cik, "company_id": company_id, "skipped": True}
    counts: dict[str, int] = defaultdict(int)
    subs = {r["adsh"]: r for r in data["sub"]}
    if dropped := drop_after_windows(conn, predecessors, subs):
        counts["outside_predecessor_window"] = dropped
        if not subs:
            # nothing of this directory belongs here: delete nothing either
            logger.warning("fsn_load.all_outside_predecessor_window", cik=cik, **counts)
            return {"cik": cik, "company_id": company_id, "skipped": True, **counts}
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(f"set local statement_timeout = '{STATEMENT_TIMEOUT}'")
            # --- tags and dims (shared, upsert) ---
            tag_pairs = {(r["tag"], r["version"]) for r in data["tag"]}
            for t in ("pre", "num"):
                tag_pairs |= {(r["tag"], r["version"]) for r in data[t]}
            for r in data["cal"]:
                tag_pairs.add((r["ptag"], r["pversion"]))
                tag_pairs.add((r["ctag"], r["cversion"]))
            tag_meta = {(r["tag"], r["version"]): r for r in data["tag"]}
            cur.executemany(
                """
                insert into fsn.tag (tag, version, custom, abstract, datatype, iord, crdr, tlabel)
                values (%s, %s, %s, %s, %s, %s, %s, %s) on conflict (tag, version) do nothing
                """,
                [
                    (
                        t,
                        v,
                        (tag_meta.get((t, v)) or {}).get("custom") == "1",
                        (tag_meta.get((t, v)) or {}).get("abstract") == "1",
                        (tag_meta.get((t, v)) or {}).get("datatype") or None,
                        (tag_meta.get((t, v)) or {}).get("iord") or None,
                        (tag_meta.get((t, v)) or {}).get("crdr") or None,
                        (tag_meta.get((t, v)) or {}).get("tlabel") or None,
                    )
                    for t, v in sorted(tag_pairs)
                ],
            )
            cur.execute(
                "select id, tag, version from fsn.tag where (tag, version) in (select unnest(%s::text[]), unnest(%s::text[]))",
                ([t for t, _ in tag_pairs], [v for _, v in tag_pairs]),
            )
            tag_id = {(t, v): i for i, t, v in cur.fetchall()}
            dims = {r["dimhash"]: r for r in data["dim"]}
            cur.executemany(
                "insert into fsn.dim (dimh, segments, segt) values (%s, %s, %s) on conflict (dimh) do nothing",
                [
                    (h, r.get("segments") or None, r.get("segt") == "1")
                    for h, r in dims.items()
                    if h != NO_DIM
                ],
            )
            cur.execute(
                "select id, dimh from fsn.dim where dimh = any(%s)",
                (list(dims) + [NO_DIM],),
            )
            dim_id = {h: i for i, h in cur.fetchall()}
            # --- filings: delete this company's own, insert all (others only if absent) ---
            acc_sha = m.get("accession_sha256") or {}
            if increment:
                if not bulk_missing and any(
                    not r["fsn_set"].startswith(EDGAR_SET_PREFIX) for r in subs.values()
                ):
                    raise ValueError(
                        "an increment directory holds EDGAR-built filings only"
                    )
                cur.execute(
                    "select accession, fsn_set, src_sha256 from fsn.filing where accession = any(%s)",
                    (list(subs),),
                )
                held = {a: (fs, sha) for a, fs, sha in cur.fetchall()}
                stale = []
                for a in list(subs):
                    if a not in held:
                        continue
                    fs, sha = held[a]
                    if bulk_missing:
                        counts["held_not_touched"] += 1  # insert-only by accession
                        subs.pop(a)
                    elif not fs.startswith(EDGAR_SET_PREFIX):
                        counts["held_from_fsn_set"] += 1  # the SEC set wins
                        subs.pop(a)
                    elif sha == acc_sha.get(a) and not force:
                        counts["unchanged"] += 1
                        subs.pop(a)
                    else:
                        stale.append(a)
                cur.execute(
                    "delete from fsn.filing where accession = any(%s) and fsn_set like 'edgar:%%'",
                    (stale,),
                )
                counts["filings_deleted"] = cur.rowcount
                if not subs:
                    logger.info("fsn_load.increment_nothing_new", cik=cik, **counts)
                    return {
                        "cik": cik,
                        "company_id": company_id,
                        "skipped": True,
                        **counts,
                    }
            else:
                # EDGAR-built filings the directory does not carry stay (their FSN set has not arrived)
                # ...and so does every filing this directory does not own (_replaced_by_full_load)
                replaced = _replaced_by_full_load(
                    cur, predecessors, company_id, cik, subs
                )
                assert_replace_keeps(
                    "fsn_load",
                    company_id,
                    set(replaced),
                    set(subs),
                    set(),
                    replaced.get,
                    floor=None,  # a stored filing of any date is a loss
                )
                cur.execute(
                    "delete from fsn.filing where company_id = %s and accession = any(%s)",
                    (company_id, list(replaced)),
                )
                counts["filings_deleted"] = cur.rowcount
                cur.execute(
                    "select count(*) from fsn.filing where company_id = %s and fsn_set like 'edgar:%%'",
                    (company_id,),
                )
                counts["edgar_filings_kept"] = cur.fetchone()[0]
            sub_ciks = {r["cik"].zfill(10) for r in subs.values()}
            successors = {s for c in sub_ciks for s, _, _ in _windows(predecessors, c)}
            cur.execute(
                "select cik, id from core.company where cik = any(%s)",
                (sorted(sub_ciks | successors),),
            )
            cid_of = dict(cur.fetchall())

            # a company directory holds its whole history (fsn_store.shard writes predecessor
            # registrants' filings into it, core.company_history_source). A filer cik outside the
            # company master belongs to the company whose window holds the filing's period, whatever
            # directory is being loaded; with no window it is this company's predecessor
            def owner_of(r) -> int:
                c = r["cik"].zfill(10)
                if c in cid_of:
                    return cid_of[c]
                succ = history_owner(predecessors, c, (r.get("period") or "").strip())
                return cid_of.get(succ, company_id)

            cur.executemany(
                """
                insert into fsn.filing (accession, company_id, cik, form, period, fy, fp, fye, filed, accepted,
                                        amendment, prevrpt, aciks, fsn_set, src_sha256)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (accession) do nothing
                """,
                [
                    (
                        a,
                        owner_of(r),
                        r["cik"].zfill(10),
                        r["form"],
                        _d8(r.get("period")),
                        _int(r.get("fy")),
                        r.get("fp") or None,
                        r.get("fye") or None,
                        _d8(r.get("filed")),
                        _ts(r.get("accepted")),
                        r["form"].endswith("/A"),
                        r.get("prevrpt") == "1",
                        [c.zfill(10) for c in (r.get("aciks") or "").split() if c],
                        r["fsn_set"],
                        acc_sha.get(a) or m.get("file_sha256", {}).get("sub"),
                    )
                    for a, r in subs.items()
                ],
            )
            cur.execute(
                "select accession, id, company_id from fsn.filing where accession = any(%s)",
                (list(subs),),
            )
            filing_rows = cur.fetchall()
            filing_id = {a: i for a, i, _ in filing_rows}
            filing_company = {a: c for a, _, c in filing_rows}
            # rows of filings owned by another company that already existed are not re-inserted
            cur.execute(
                "select filing_id from fsn.line where filing_id = any(%s) limit 1",
                ([i for _, i, c in filing_rows if c != company_id],),
            )
            foreign_loaded = (
                {i for _, i, c in filing_rows if c != company_id}
                if cur.fetchone()
                else set()
            )
            own = {a for a, i, _ in filing_rows if i not in foreign_loaded}
            counts["filings"] = len(own)
            # --- reports ---
            counts["report"] = _copy(
                cur,
                "fsn.report",
                (
                    "filing_id",
                    "report",
                    "rfile",
                    "menucat",
                    "shortname",
                    "longname",
                    "roleuri",
                    "parentreport",
                    "ultparentrpt",
                ),
                [
                    (
                        filing_id[r["adsh"]],
                        _int(r["report"]),
                        r.get("rfile") or None,
                        r.get("menucat") or None,
                        r.get("shortname") or None,
                        r.get("longname") or None,
                        r.get("roleuri") or None,
                        _int(r.get("parentreport")),
                        _int(r.get("ultparentrpt")),
                    )
                    for r in _first_per_key(
                        (r for r in data["ren"] if r["adsh"] in own),
                        lambda r: (r["adsh"], _int(r["report"])),
                    )
                ],
            )
            # --- lines ---
            seen_lines: set[tuple] = set()
            line_rows = []
            for r in data["pre"]:
                if r["adsh"] not in own:
                    continue
                k = (filing_id[r["adsh"]], _int(r["report"]), _int(r["line"]))
                if k in seen_lines:
                    continue
                seen_lines.add(k)
                line_rows.append(
                    (
                        *k,
                        r["stmt"],
                        r.get("inpth") == "1",
                        tag_id[(r["tag"], r["version"])],
                        r.get("prole") or None,
                        r.get("plabel") or None,
                        r.get("negating") == "1",
                    )
                )
            counts["line"] = _copy(
                cur,
                "fsn.line",
                (
                    "filing_id",
                    "report",
                    "line",
                    "stmt",
                    "inpth",
                    "tag_id",
                    "prole",
                    "plabel",
                    "negating",
                ),
                line_rows,
            )
            # --- values ---
            seen_vals: set[tuple] = set()
            val_rows = []
            for r in data["num"]:
                if r["adsh"] not in own:
                    continue
                fid = filing_id[r["adsh"]]
                vk = (
                    fid,
                    tag_id[(r["tag"], r["version"])],
                    _d8(r["ddate"]),
                    _int(r["qtrs"], 0),
                    r["uom"],
                    dim_id.get(r["dimh"], dim_id[NO_DIM]),
                    _int(r.get("iprx"), 0),
                    r.get("coreg") or "",
                )
                if vk in seen_vals:
                    counts["num_duplicate_key"] += 1
                    continue
                seen_vals.add(vk)
                val_rows.append(
                    (
                        *vk,
                        filing_company[r["adsh"]],
                        _num(r.get("value")),
                        r.get("footnote") or None,
                        _float(r.get("durp")),
                        _float(r.get("datp")),
                        _int(r.get("dcml")),
                    )
                )
            counts["value"] = _copy(
                cur,
                "fsn.value",
                (
                    "filing_id",
                    "tag_id",
                    "ddate",
                    "qtrs",
                    "uom",
                    "dim_id",
                    "iprx",
                    "coreg",
                    "company_id",
                    "value",
                    "footnote",
                    "durp",
                    "datp",
                    "dcml",
                ),
                val_rows,
            )
            # --- calc arcs ---
            seen_arcs: set[tuple] = set()
            arc_rows = []
            for r in data["cal"]:
                if r["adsh"] not in own:
                    continue
                k = (filing_id[r["adsh"]], _int(r["grp"]), _int(r["arc"]))
                if k in seen_arcs:
                    continue
                seen_arcs.add(k)
                arc_rows.append(
                    (
                        *k,
                        tag_id[(r["ptag"], r["pversion"])],
                        tag_id[(r["ctag"], r["cversion"])],
                        _weight(r.get("negative")),
                    )
                )
            counts["calc_arc"] = _copy(
                cur,
                "fsn.calc_arc",
                ("filing_id", "grp", "arc", "parent_tag_id", "child_tag_id", "weight"),
                arc_rows,
            )
            # fsn.company_load keys the full reload; an increment leaves it alone
            if not increment:
                cur.execute(
                    """
                    insert into fsn.company_load (company_id, cik, input_sha256, loader_commit, row_counts, run_id)
                    values (%s, %s, %s, %s, %s::jsonb, %s::uuid)
                    on conflict (company_id) do update set input_sha256 = excluded.input_sha256,
                        loader_commit = excluded.loader_commit, row_counts = excluded.row_counts,
                        run_id = excluded.run_id, loaded_at = now()
                    """,
                    (
                        company_id,
                        cik,
                        m["input_sha256"],
                        loader_commit,
                        json.dumps(dict(counts)),
                        run_id,
                    ),
                )
    logger.info("fsn_load.company", cik=cik, **counts)
    return {"cik": cik, "company_id": company_id, "skipped": False, **counts}


def _first_per_key(rows, key):
    """The first row of each key, in order: an accession published in two SEC sets repeats its report rows
    (CIK 0000030554, 2026-11-30: UniqueViolation report_pkey). Pure."""
    seen = set()
    for r in rows:
        k = key(r)
        if k in seen:
            continue
        seen.add(k)
        yield r


def run(
    conn: psycopg.Connection,
    companies_root: Path,
    ciks: list[str] | None = None,
    *,
    force: bool = False,
    git_commit: str | None = None,
    predecessors: Predecessors | None = None,
    connect: Callable[[], psycopg.Connection] | None = None,
    increment: bool = False,
    input_sha: str | None = None,
    bulk_missing: bool = False,
) -> dict[str, Any]:
    """Load every (or the named) company directories; one rule_run for the batch. input_sha: the sha256 of the
    dispatched CIK list (pipeline-fsn-write.yml `ciks`), recorded in the run's stats.
    increment: EDGAR-built directories (load_company, module docstring).

    A company that fails is rolled back and skipped. If the failure LOST the connection (the pooler dropped it:
    FSN write run 42561798991, shards 4/6/7), `connect` opens a fresh one and that company is tried once more;
    without `connect` the run stops with the error instead of dying inside rollback(). Connections opened here
    are closed here; the caller's `conn` is never closed. Each company is one transaction, so a retry repeats
    nothing that was committed."""
    loader_commit = git_commit or _git_commit()
    dirs = sorted(
        d
        for d in companies_root.iterdir()
        if d.is_dir() and (d / "manifest.json").exists()
    )
    if ciks:
        want = {c.zfill(10) for c in ciks}
        dirs = [d for d in dirs if d.name in want]
    run_id = start_rule_run(
        conn, RULE_ID, "apply", "on", [d.name for d in dirs], git_commit=loader_commit
    )
    conn.commit()
    out: dict[str, Any] = {
        "run_id": run_id,
        "companies": 0,
        "skipped": 0,
        "errors": 0,
        "value": 0,
        "line": 0,
    }
    if input_sha:
        out["input_ciks_sha256"] = input_sha
    out["reconnects"] = 0
    current = conn
    try:
        for d in dirs:
            r = None
            for attempt in (1, 2):
                try:
                    r = load_company(
                        current,
                        d,
                        loader_commit=loader_commit,
                        run_id=run_id,
                        force=force,
                        predecessors=predecessors,
                        increment=increment,
                        bulk_missing=bulk_missing,
                    )
                    current.commit()
                    break
                except Exception as exc:  # noqa: BLE001
                    if not _alive(current):
                        if connect is None:
                            raise
                        if current is not conn:
                            current.close()
                        current = connect()
                        out["reconnects"] += 1
                        logger.warning(
                            "fsn_load.reconnected",
                            cik=d.name,
                            attempt=attempt,
                            error=repr(exc)[:200],
                        )
                        if attempt == 1:
                            continue
                    else:
                        # a connection that died unnoticed: safe_rollback reconnects instead of raising
                        rolled = safe_rollback(current, stage="fsn_load", cik=d.name)
                        if rolled is not current:
                            if current is not conn:
                                current.close()
                            current = rolled
                            out["reconnects"] += 1
                    logger.warning(
                        "fsn_load.company_failed", cik=d.name, error=repr(exc)[:200]
                    )
                    out["errors"] += 1
                    r = None
                    break
            if r is None:
                continue
            if r.get("skipped"):
                out["skipped"] += 1
            else:
                out["companies"] += 1
                out["value"] += r.get("value", 0)
                out["line"] += r.get("line", 0)
        finish_rule_run(current, run_id, out)
        current.commit()
    finally:
        if current is not conn:
            current.close()
    return out


def plan(
    conn: psycopg.Connection,
    companies_root: Path,
    ciks: list[str] | None = None,
    *,
    predecessors: Predecessors | None = None,
    increment: bool = False,
    force: bool = False,
    bulk_missing: bool = False,
) -> dict[str, Any]:
    """Dry run of `run`: what loading these directories would write, with NO write (the connection is put in a
    read-only transaction, so any write would raise; no rule_run row is started). Per company: the accessions
    that would be inserted, those already in fsn.filing from the same bytes (unchanged), those held by an SEC
    FSN set (the SEC set wins), and those an EDGAR-built copy would replace; plus the pre/num row counts of the
    accessions that would be written."""
    predecessors = predecessors or {}
    dirs = sorted(
        d
        for d in companies_root.iterdir()
        if d.is_dir() and (d / "manifest.json").exists()
    )
    if ciks:
        want = {c.zfill(10) for c in ciks}
        dirs = [d for d in dirs if d.name in want]
    conn.rollback()
    conn.read_only = True
    out: dict[str, Any] = {"mode": "dry_run", "increment": increment, "companies": {}}
    totals: dict[str, int] = defaultdict(int)
    try:
        for d in dirs:
            data = read(d)
            m = data["manifest"]
            cik = m["cik"]
            row = conn.execute(
                "select id from core.company where cik = %s",
                (_dir_cik(predecessors, cik),),
            ).fetchone()
            if row is None:
                out["companies"][cik] = {"error": f"no core.company for cik {cik}"}
                totals["errors"] += 1
                continue
            subs = {r["adsh"]: r for r in data["sub"]}
            totals["outside_predecessor_window"] += drop_after_windows(
                conn, predecessors, subs
            )
            acc_sha = m.get("accession_sha256") or {}
            held = {
                a: (fs, sha)
                for a, fs, sha in conn.execute(
                    "select accession, fsn_set, src_sha256 from fsn.filing where accession = any(%s)",
                    (list(subs),),
                ).fetchall()
            }
            insert, unchanged, sec_held, replace = [], [], [], []
            for a in subs:
                if a not in held:
                    insert.append(a)
                    continue
                fs, sha = held[a]
                if bulk_missing:
                    sec_held.append(a)  # held in any set: not touched
                elif not increment:
                    replace.append(
                        a
                    )  # a full load deletes and reinserts the company's own
                elif not fs.startswith(EDGAR_SET_PREFIX):
                    sec_held.append(a)
                elif sha == acc_sha.get(a) and not force:
                    unchanged.append(a)
                else:
                    replace.append(a)
            new = set(insert) | set(replace)
            out["companies"][cik] = {
                "company_id": row[0],
                "insert": sorted(insert),
                "replace": sorted(replace),
                "unchanged": len(unchanged),
                "held_by_sec_set": sorted(sec_held),
                "forms": sorted({subs[a]["form"] for a in new}),
                "periods": sorted({subs[a].get("period", "") for a in new}),
                "num_rows": sum(1 for r in data["num"] if r.get("adsh") in new),
            }
            totals["accessions_inserted"] += len(insert)
            totals["accessions_replaced"] += len(replace)
            totals["accessions_held_by_sec_set"] += len(sec_held)
            totals["companies"] += 1
    finally:
        conn.rollback()
        conn.read_only = False
    out["totals"] = dict(totals)
    return out


def _alive(conn: psycopg.Connection) -> bool:
    """False when the connection is gone (closed or broken), so rollback() itself would raise."""
    return not (conn.closed or conn.broken)
