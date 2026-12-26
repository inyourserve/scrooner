#!/usr/bin/env python3
"""Helpers of .github/workflows/pipeline-recalc.yml (scoped recalculation on GitHub instead of the shared Mac).

validate            check the dispatch inputs from env; fails closed. Run in EVERY job that may write: a "re-run failed
                    jobs" skips the first job, so the write confirmation is re-checked where the write happens.
cohort              --ciks / --cohort-file, --shards  -> {"shard":[{"i":0,"ciks":"..."}]} (company-disjoint)
companies           --ciks -> "<ids>\\t<tickers>" from core.company (read only)
tickers             --ciks -> tickers from the resolver files, else the rank source (no database)
snapshot            --ciks --out: the stored analytics.cell_proof rows (read only), taken BEFORE the proof runs
diff                --report --before --out: cells whose proof differs from the stored row
resolver-diff       --before DIR --after DIR --tickers --out: resolver values that differ
usd-guard           --ciks --out DIR [--write]: common/usd_guard.enforce per company, only for the CIKs of
                    usd_guard_ciks.txt; without --write every company is rolled back
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

MAX_SHARDS, MAX_CIKS, MAX_TIMEOUT_MIN, MAX_STATEMENT_S = 4, 1000, 300, 1800
TASKS = ("proof", "resolve", "drain-plan", "usd-guard")
WRITE_TASKS = ("proof", "usd-guard")
USD_GUARD_ALLOWLIST = Path(__file__).with_name("usd_guard_ciks.txt")
KEY = ("cik", "data_point_name", "period_grain", "period_start", "period_end")
COMPARED = ("verdict", "reason_code", "shown_value")


def statement_ms(text: str) -> int:
    m = re.fullmatch(r"([1-9][0-9]{0,3})(s|min)", text or "")
    seconds = int(m[1]) * (60 if m[2] == "min" else 1) if m else 0
    if not 0 < seconds <= MAX_STATEMENT_S:
        raise ValueError("statement_timeout must be like 300s or 10min, at most 30min")
    return seconds * 1000


def validate(env) -> None:
    task, mode = env.get("IN_TASK", ""), env.get("IN_MODE", "")
    if env.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise ValueError("workflow_dispatch only")
    if task not in TASKS:
        raise ValueError(f"task must be one of {TASKS}")
    if mode not in ("dry-run", "write"):
        raise ValueError("mode must be dry-run or write")
    if env.get("IN_SHARDS", "") not in {str(n) for n in range(1, MAX_SHARDS + 1)}:
        raise ValueError(f"shards must be 1-{MAX_SHARDS}")
    minutes = env.get("IN_TIMEOUT_MINUTES", "")
    if not re.fullmatch(r"[1-9][0-9]{0,2}", minutes) or int(minutes) > MAX_TIMEOUT_MIN:
        raise ValueError(f"timeout_minutes must be 1-{MAX_TIMEOUT_MIN}")
    statement_ms(env.get("IN_STATEMENT_TIMEOUT", ""))
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", env.get("IN_CODE_REF", "")):
        raise ValueError("bad code_ref")
    if not re.fullmatch(r"[0-9]{0,20}", env.get("IN_EXTRACT_RUN_ID", "")):
        raise ValueError("extract_run_id must be a run id")
    if task == "usd-guard":
        if env.get("IN_COHORT_FILE", "").strip():
            raise ValueError("usd-guard takes ciks, not a cohort_file")
        usd_guard_ciks(env.get("IN_CIKS", ""))
    # any re-run is refused: "re-run failed jobs" skips admission and the gate, and would carry a write confirmation over
    if env.get("GITHUB_RUN_ATTEMPT") != "1":
        raise ValueError("a re-run is refused: dispatch a new run")
    confirm = env.get("IN_CONFIRM_WRITE", "")
    if mode == "dry-run":
        if confirm:
            raise ValueError("confirm_write is set on a dry run: leave it empty")
        return
    if confirm != "yes":
        raise ValueError(
            "write mode needs confirm_write=yes, set for this run after the founder's typed approval"
        )
    if task not in WRITE_TASKS:
        raise ValueError(
            f"{task} is dry-run only here (resolver commits: resolver-data-refresh.yml)"
        )
    if env.get("GITHUB_REF") != "refs/heads/main" or env.get("IN_CODE_REF") != "main":
        raise ValueError("a write runs only the workflow and code of main")


def parse_ciks(
    ciks: str = "", cohort_file: str = "", root: Path = Path(".")
) -> list[str]:
    """10-digit CIKs, order kept, duplicates dropped. A cohort file is a repo file: a CSV with a `cik` column, or a list."""
    if bool(ciks.strip()) == bool(cohort_file.strip()):
        raise ValueError("give exactly one of ciks or cohort_file")
    if cohort_file.strip():
        path = (root / cohort_file.strip()).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError(
                f"cohort_file is not a file of the repository: {cohort_file}"
            )
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        header = [h.strip().lower() for h in lines[0].split(",")] if lines else []
        if "cik" in header:
            tokens = [r[header.index("cik")] for r in csv.reader(lines[1:]) if r]
        else:
            tokens = [
                t
                for line in lines
                if not line.startswith("#")
                for t in re.split(r"[,\s]+", line)
            ]
    else:
        tokens = re.split(r"[,\s]+", ciks)
    tokens = [t.strip() for t in tokens if t.strip()]
    bad = [t for t in tokens if not re.fullmatch(r"[0-9]{1,10}", t)]
    if bad:
        raise ValueError(f"not a CIK: {bad[:5]}")
    out = list(dict.fromkeys(t.zfill(10) for t in tokens))
    if not 0 < len(out) <= MAX_CIKS:
        raise ValueError(f"1-{MAX_CIKS} CIKs, got {len(out)}")
    return out


def usd_guard_ciks(ciks: str) -> list[str]:
    """parse_ciks, refusing any CIK outside the committed list."""
    wanted = parse_ciks(ciks)
    allowed = set(
        parse_ciks(
            cohort_file=USD_GUARD_ALLOWLIST.name, root=USD_GUARD_ALLOWLIST.parent
        )
    )
    outside = [c for c in wanted if c not in allowed]
    if outside:
        raise ValueError(f"not on the usd-guard list: {outside[:5]}")
    return wanted


def matrix(ciks: list[str], shards: int) -> dict:
    n = max(1, min(shards, MAX_SHARDS, len(ciks)))
    return {"shard": [{"i": i, "ciks": ",".join(ciks[i::n])} for i in range(n)]}


def _connect():
    import psycopg

    conn = psycopg.connect(os.environ["DATABASE_URL"], prepare_threshold=None)
    conn.read_only = True
    conn.execute(
        "select set_config('statement_timeout', %s, true)",
        (str(statement_ms(os.environ["IN_STATEMENT_TIMEOUT"])),),
    )
    return conn


BEFORE_COLUMNS = (
    "cik",
    "company_id",
    "metric_value_id",
    "metric_name",
    "period_start",
    "period_end",
    "period_label",
    "value",
    "is_null_reason",
    "badge",
    "source_fact_ids",
)


def usd_guard_run(conn, ciks: list[str], write: bool, out: Path) -> list[dict]:
    """usd_guard.enforce for each CIK, one transaction each: committed when `write`, else rolled back. The rows it is
    about to blank are written to usd-guard-before.csv first; a count that differs from them aborts that company."""
    from scrooner_pipeline.common import usd_guard

    found = dict(
        conn.execute(
            "select cik, id from core.company where cik = any(%s)", (ciks,)
        ).fetchall()
    )
    conn.rollback()
    missing = [c for c in ciks if c not in found]
    if missing:
        raise ValueError(f"no core.company row for {missing}")
    timeout = str(statement_ms(os.environ["IN_STATEMENT_TIMEOUT"]))
    neutral = sorted(usd_guard.currency_neutral_metrics())
    summary = []
    with open(out / "usd-guard-before.csv", "w", newline="") as fh:
        before = csv.writer(fh)
        before.writerow(BEFORE_COLUMNS)
        for cik in ciks:
            cid = found[cik]
            try:
                conn.execute(
                    "select set_config('statement_timeout', %s, true)", (timeout,)
                )
                currency = usd_guard.non_usd_companies(conn, [cid]).get(cid)
                rows = conn.execute(
                    "select v.id, d.metric_name, v.period_start, v.period_end, v.period_label, v.value,"
                    " v.is_null_reason, v.badge, v.source_fact_ids from analytics.metric_value v"
                    " join analytics.metric_definition d on d.id = v.metric_definition_id"
                    " where v.company_id = %s and v.value is not null order by v.id",
                    (cid,),
                ).fetchall()
                hit = [r for r in rows if currency and r[1] not in neutral]
                before.writerows((cik, cid, *r) for r in hit)
                fh.flush()
                blanked = usd_guard.enforce(conn, cid)
                if blanked != len(hit):
                    raise ValueError(
                        f"{cik}: the guard blanks {blanked} rows, expected {len(hit)}: rolled back"
                    )
                conn.commit() if write else conn.rollback()
            except BaseException:
                conn.rollback()
                raise
            summary.append(
                dict(
                    cik=cik,
                    company_id=cid,
                    currency=currency or "USD",
                    blanked=blanked,
                    kept=len(rows) - blanked,
                )
            )
            print(
                f"{cik} company_id={cid} currency={currency or 'USD'} blanked={blanked} kept={len(rows) - blanked}",
                flush=True,
            )
    _write_csv(out / "usd-guard.csv", summary, list(summary[0]))
    print(
        f"usd-guard {'WRITE' if write else 'DRY RUN (rolled back)'}: {len(summary)} companies,"
        f" blanked={sum(r['blanked'] for r in summary)} kept={sum(r['kept'] for r in summary)}"
    )
    return summary


def _norm(column: str, value) -> str:
    if value is None:
        return ""
    if column == "shown_value":
        return format(Decimal(str(value)).normalize(), "f")
    return value.isoformat() if isinstance(value, date) else str(value)


def proof_diff(before: list[dict], report: list[dict]) -> list[dict]:
    def by_key(rows):
        return {tuple(_norm(k, r.get(k)) for k in KEY): r for r in rows}

    old, new = by_key(before), by_key(report)
    out = []
    for key in sorted(set(old) | set(new)):
        o, n = old.get(key, {}), new.get(key, {})
        values = {c: (_norm(c, o.get(c)), _norm(c, n.get(c))) for c in COMPARED}
        status = "not_stored" if not o else "not_computed" if not n else "changed"
        if status == "changed" and all(a == b for a, b in values.values()):
            continue
        row = dict(zip(KEY, key, strict=True), status=status)
        for c, (a, b) in values.items():
            row[f"stored_{c}"], row[f"run_{c}"] = a, b
        out.append(row)
    return out


def resolver_diff(before: Path, after: Path, tickers: list[str]) -> list[dict]:
    key = ("data_point", "period_end", "grain", "column")

    def rows(path: Path) -> dict:
        if not path.is_file():
            return {}
        with open(path, newline="", encoding="utf-8-sig") as fh:
            out = collections.defaultdict(list)
            for r in csv.DictReader(fh):
                out[tuple(r.get(k) or "" for k in key)].append(r.get("value") or "")
            return {k: "|".join(sorted(v)) for k, v in out.items()}

    result = []
    for t in tickers:
        old, new = rows(before / f"{t}.csv"), rows(after / f"{t}.csv")
        for k in sorted(set(old) | set(new)):
            if old.get(k) != new.get(k):
                result.append(
                    dict(
                        zip(key, k, strict=True),
                        ticker=t,
                        old_value=old.get(k, ""),
                        new_value=new.get(k, ""),
                    )
                )
    return result


def _write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, columns)
        w.writeheader()
        w.writerows(rows)


def _jsonl(path: Path) -> list[dict]:
    return (
        [
            json.loads(line, parse_float=Decimal)
            for line in path.read_text().splitlines()
            if line.strip()
        ]
        if path.is_file()
        else []
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "cmd",
        choices=(
            "validate",
            "cohort",
            "companies",
            "tickers",
            "snapshot",
            "diff",
            "resolver-diff",
            "usd-guard",
        ),
    )
    for flag in ("ciks", "cohort-file", "out", "report", "before", "after", "tickers"):
        ap.add_argument(f"--{flag}", default="")
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "usd-guard":
        if a.write:
            # the command that commits checks the confirmation itself
            validate(os.environ)
            if os.environ.get("IN_MODE") != "write":
                raise ValueError("--write on a run whose mode is not write")
        ciks = usd_guard_ciks(a.ciks)
        from scrooner_pipeline.db.connection import connect

        with connect(os.environ["DATABASE_URL"], prepare_threshold=None) as conn:
            usd_guard_run(conn, ciks, a.write, Path(a.out))
    elif a.cmd == "validate":
        validate(os.environ)
    elif a.cmd == "cohort":
        print(json.dumps(matrix(parse_ciks(a.ciks, a.cohort_file), a.shards)))
    elif a.cmd in ("companies", "snapshot"):
        ciks = parse_ciks(a.ciks)
        with _connect() as conn:
            if a.cmd == "companies":
                found = conn.execute(
                    "select id, primary_ticker, cik from core.company where cik = any(%s) order by id",
                    (ciks,),
                ).fetchall()
                missing = set(ciks) - {r[2] for r in found}
                if missing:
                    raise ValueError(f"no core.company row for {sorted(missing)}")
                print(
                    ",".join(str(r[0]) for r in found)
                    + "\t"
                    + "|".join(r[1] or "" for r in found)
                )
            else:
                cur = conn.execute(
                    "select c.cik, p.data_point_name, p.period_grain, p.period_start, p.period_end, p.verdict, p.reason_code,"
                    " p.shown_value from analytics.cell_proof p join core.company c on c.id = p.company_id"
                    " where c.cik = any(%s) and p.basis = 'latest' and p.rule_id = 'proof.cell_proof@1' and p.period_end >= '2015-01-01'",
                    (ciks,),
                )
                names = [d.name for d in cur.description]
                with open(a.out, "w") as fh:
                    for r in cur:
                        fh.write(
                            json.dumps(
                                {
                                    k: (None if v is None else str(v))
                                    for k, v in zip(names, r, strict=True)
                                }
                            )
                            + "\n"
                        )
    elif a.cmd == "tickers":
        sys.path.insert(0, "data-team/tags/line_map/tools")
        import data_refresh as dr

        known = {c: t for t, c in dr.rank_source_ciks().items()}
        known |= {c: t for t, c in dr.ticker_ciks(dr.resolver_dir()).items()}
        ciks = parse_ciks(a.ciks)
        missing = [c for c in ciks if c not in known]
        if missing:
            raise ValueError(f"no ticker for {missing}")
        print(",".join(known[c] for c in ciks))
    elif a.cmd == "diff":
        rows = proof_diff(_jsonl(Path(a.before)), _jsonl(Path(a.report)))
        _write_csv(
            Path(a.out),
            rows,
            [
                *KEY,
                "status",
                *[f"{p}_{c}" for c in COMPARED for p in ("stored", "run")],
            ],
        )
        print(
            f"{len(rows)} cells differ from the stored proof: {dict(collections.Counter(r['status'] for r in rows))}"
        )
    else:
        rows = resolver_diff(
            Path(a.before), Path(a.after), [t for t in a.tickers.split(",") if t]
        )
        _write_csv(
            Path(a.out),
            rows,
            [
                "ticker",
                "data_point",
                "period_end",
                "grain",
                "column",
                "old_value",
                "new_value",
            ],
        )
        print(f"{len(rows)} resolver cells differ")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"::error::{exc}")
        raise SystemExit(1) from exc
