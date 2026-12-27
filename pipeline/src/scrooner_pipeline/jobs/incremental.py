"""Typer CLI: daily/scheduled catch-up (doc 08 Day 5). Fetches SEC's daily
index for every published date not yet indexed and records genuinely-new filing metadata into
raw.sec_filing_documents. See collector/filings.py's module docstring for
the scope decision (CIKs filtered to raw.company_universe by default) and
the idempotency design (ON CONFLICT DO NOTHING on (cik, accession_number)
is what "genuinely new" means here).

Timing-interpretation decision (doc/learnings/day-05-incremental-updates.md
has the full reasoning): doc 08's "Done when" text says "running it a day
after bootstrap finds only genuinely new filings" -- this session cannot
literally wait a day, so the test is: run once against a real recent PAST
date (index is finalized/immutable once published, unlike "today" which
may still be accumulating filings), confirm the results are plausible
against live EDGAR; run the identical command again for the SAME date and
confirm zero new rows the second time. That's a real, live proxy for "does
not reprocess/duplicate" without needing to wait 24 hours.
"""

import re
from datetime import date, datetime, timedelta

import httpx
import structlog
import typer

from scrooner_pipeline.collector.companyfacts import bootstrap_companyfacts
from scrooner_pipeline.collector.filings import collect_daily_filings
from scrooner_pipeline.collector.identity import get_all_ciks
from scrooner_pipeline.collector.retry import (
    finish_run,
    make_params_key,
    start_or_resume_run,
)
from scrooner_pipeline.collector.submissions import bootstrap_submissions
from scrooner_pipeline.collector.submissions_live import refetch_missing_submissions
from scrooner_pipeline.common.nightly_switches import LIVE_REFETCH, switch_on
from scrooner_pipeline.db.connection import get_connection

app = typer.Typer()
logger = structlog.get_logger()


def _finish_run_safely(run_id: int, status: str, stats: dict) -> None:
    """Same rationale as jobs/bootstrap.py's _finish_run_safely -- see
    doc/learnings/day-04-retry-and-resume.md. A short-lived incremental run
    is much less likely to hit a stale-connection failure than a 30-minute
    bulk download, but the fix is cheap and this keeps both jobs' failure
    paths consistent rather than one being safe and the other not."""
    try:
        with get_connection() as fresh_conn:
            finish_run(fresh_conn, run_id, status, stats)
    except Exception:
        logger.exception(
            "collector_runs.finish_run_failed", run_id=run_id, intended_status=status
        )


def _parse_ciks(ciks: str | None) -> set[str] | None:
    if not ciks:
        return None
    return {c.strip().zfill(10) for c in ciks.split(",") if c.strip()}


def _parse_date(date_str: str) -> date:
    return datetime.strptime(date_str, "%Y-%m-%d").date()


# How far back a run looks for published index dates that were never indexed, and how many it processes at
# most. 2026-12-25: each run took one date (the newest published), so a missed night was never recovered and
# 8 of the last 17 business days were never indexed.
LOOKBACK_DAYS = 60
MAX_DATES_PER_RUN = 5

_INDEX_NAME = re.compile(r"master\.(\d{8})\.idx$")

# raw.collector_runs is the stored index state: a date is indexed when a full-scope run for it succeeded and
# found the index. params_key is make_params_key(None, None, "date=YYYY-MM-DD").
INDEXED_DATES_SQL = """
select params_key from raw.collector_runs
where job = 'incremental' and status = 'succeeded'
  and params_key like %s
  and not (stats ? 'no_index_published')
"""


def _published_index_dates(today: date, lookback_days: int) -> list[date]:
    """Every date in [today - lookback_days, today) that SEC lists a daily master index for, oldest first. Read
    from SEC's own quarter directory listing, so holidays and weekends need no guessing. Today is excluded: its
    index may still be accumulating filings."""
    from scrooner_pipeline.collector.filings import ARCHIVES_BASE
    from scrooner_pipeline.common.sec_client import SECClient

    start = today - timedelta(days=lookback_days)
    days = (today - start).days
    quarters = sorted(
        {
            (d.year, (d.month - 1) // 3 + 1)
            for d in (start + timedelta(days=i) for i in range(days + 1))
        }
    )
    found: set[date] = set()
    with SECClient() as sec:
        for year, quarter in quarters:
            url = f"{ARCHIVES_BASE}edgar/daily-index/{year}/QTR{quarter}/index.json"
            try:
                listing = sec.get_json(url)
            except httpx.HTTPStatusError as exc:
                # a quarter that has just begun has no directory yet (SEC answers 403 or 404 for a missing one)
                first = date(year, 3 * quarter - 2, 1)
                if exc.response.status_code in (403, 404) and (today - first).days <= 5:
                    continue
                raise
            for item in listing["directory"]["item"]:
                match = _INDEX_NAME.search(item["name"])
                if match:
                    day = datetime.strptime(match.group(1), "%Y%m%d").date()
                    if start <= day < today:
                        found.add(day)
    if not found:
        raise RuntimeError(
            f"SEC lists no daily index in the last {lookback_days} days -- "
            "unexpected outside a long SEC outage; check doc 07 section5's URL is still correct"
        )
    return sorted(found)


def _indexed_dates(conn) -> set[date]:
    prefix = make_params_key(None, None, extra="date=")
    rows = conn.execute(INDEXED_DATES_SQL, (prefix + "%",)).fetchall()
    return {datetime.strptime(r[0][len(prefix) :], "%Y-%m-%d").date() for r in rows}


def _missing_older_than_latest(published: list[date], indexed: set[date]) -> list[date]:
    """The freshness rule: every published date older than the latest one must be indexed."""
    return [d for d in published[:-1] if d not in indexed]


@app.command()
def daily(
    date_str: str = typer.Option(
        None,
        "--date",
        help="YYYY-MM-DD to fetch that one date only. Default: every published date not yet indexed.",
    ),
    ciks: str = typer.Option(
        None,
        help="Comma-separated CIKs to restrict to (default: all of raw.company_universe).",
    ),
    fresh: bool = typer.Option(
        False, help="Ignore any resumable run and start a brand-new one."
    ),
    max_dates: int = typer.Option(
        MAX_DATES_PER_RUN, help="Most index dates one run processes, oldest first."
    ),
    lookback_days: int = typer.Option(
        LOOKBACK_DAYS, help="How far back to look for dates never indexed."
    ),
) -> None:
    """Fetch every published SEC daily index not yet indexed (oldest first, at
    most --max-dates) and record genuinely-new filing metadata into
    raw.sec_filing_documents. Exits 1 when a published date older than the latest
    is still missing afterwards. Rerunning for the SAME date is
    idempotent -- see collector/filings.py's ON CONFLICT DO NOTHING design;
    that's what makes this safe to run daily on a schedule without
    duplicating anything, and what today's verification actually tests.

    Also refreshes raw.sec_companyfacts/raw.sec_submissions for whichever
    CIKs actually filed something on the processed dates (added 2026-09-08, found
    live: this command's own docstring only ever promised the filing
    INDEX, so companyfacts/submissions for existing companies were never
    refreshed by anything, ever -- scrooner-operations's freshness gate
    for both had been alerting every single day with no way to clear,
    because nothing kept its promise current). Reuses the same bulk-
    archive bootstrap functions jobs/bootstrap.py's own commands call,
    scoped via only_ciks to just today's filers rather than the whole
    ~5,200-company population -- correct, since a company that didn't
    file anything today has nothing new to refresh.

    Measured live 2026-09-08 against a real 25-CIK/66-file sample: ~85s
    of real work, extrapolating to up to ~45min for a typical ~800-filer
    day. A date counts as indexed only after its filers' companyfacts and
    submissions were refreshed too, so a run that fails or is killed part way
    takes the same dates again next night (inserts are idempotent and the
    refresh runs resume)."""
    explicit_ciks = _parse_ciks(ciks)
    scheduled = not date_str
    targets: list[date]
    published = _published_index_dates(date.today(), lookback_days) if scheduled else []

    with get_connection() as conn:
        only_ciks = (
            explicit_ciks if explicit_ciks is not None else set(get_all_ciks(conn))
        )
        if date_str:
            targets = [_parse_date(date_str)]
        elif explicit_ciks is not None:
            targets = published[-1:]  # a scoped test run: the latest date only
        else:
            done = _indexed_dates(conn)
            targets = [d for d in published if d not in done][:max_dates]
    typer.echo(
        f"target_dates={[d.isoformat() for d in targets]} scope={'explicit ciks' if explicit_ciks is not None else f'company_universe ({len(only_ciks)} ciks)'}"
    )

    stored: dict[date, tuple[int, dict]] = {}  # date -> its index run, not yet closed
    failed: list[str] = []
    for target_date in targets:
        with get_connection() as conn:
            ctx = start_or_resume_run(
                conn,
                job="incremental",
                only_ciks=explicit_ciks,  # params_key reflects the CALLER's scope, not the resolved company_universe set (which changes over time and shouldn't affect resumability)
                limit=None,
                force_fresh=fresh,
                run_type="incremental",
                extra_params=f"date={target_date.isoformat()}",
            )
            typer.echo(f"run_id={ctx.run_id} resumed={ctx.resumed}")
            try:
                stats = collect_daily_filings(
                    conn, for_date=target_date, run_id=ctx.run_id, only_ciks=only_ciks
                )
            except Exception as exc:
                logger.exception(
                    "incremental.date_failed", date=target_date.isoformat()
                )
                _finish_run_safely(ctx.run_id, "failed", {})
                failed.append(f"{target_date.isoformat()}: {type(exc).__name__}")
                continue
        typer.echo(f"filings: {stats} (run_id={ctx.run_id}, resumed={ctx.resumed})")
        if stats.get("errors") or stats.get("no_index_published"):
            _finish_run_safely(ctx.run_id, "failed", stats)
            failed.append(f"{target_date.isoformat()}: {stats}")
        else:
            stored[target_date] = (ctx.run_id, stats)

    try:
        _refresh_filers(sorted(stored), fresh)
    except Exception:
        for run_id, stats in stored.values():
            _finish_run_safely(run_id, "failed", stats)
        raise
    with get_connection() as conn:
        for run_id, stats in stored.values():
            finish_run(conn, run_id, "succeeded", stats)
        missing = (
            _missing_older_than_latest(published, _indexed_dates(conn))
            if scheduled and explicit_ciks is None
            else []
        )
    # After the bulk refresh, so a live payload is the newest version when the Normalizer's identity stage runs.
    if switch_on(LIVE_REFETCH):
        with get_connection() as conn:
            live = refetch_missing_submissions(conn, only_ciks=explicit_ciks)
        typer.echo(f"submissions live refetch: {live}")
    else:
        typer.echo(f"submissions live refetch: off ({LIVE_REFETCH})")
    if failed:
        typer.echo(f"incremental: FAILED dates: {'; '.join(failed)}", err=True)
    if missing:
        typer.echo(
            f"incremental: {len(missing)} published index date(s) older than the latest ({published[-1]}) "
            f"still not indexed: {', '.join(d.isoformat() for d in missing)}",
            err=True,
        )
    if failed or missing:
        raise typer.Exit(1)


def _refresh_filers(dates: list[date], fresh: bool) -> None:
    """Refresh raw companyfacts and submissions for the companies that filed on `dates`."""
    if not dates:
        return
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select distinct cik from raw.sec_filing_documents where filing_date = any(%s)",
                (dates,),
            )
            filer_ciks = {row[0] for row in cur.fetchall()}
        typer.echo(f"filers={len(filer_ciks)}")
        if not filer_ciks:
            return

        cf_ctx = start_or_resume_run(
            conn,
            job="companyfacts",
            only_ciks=filer_ciks,
            limit=None,
            force_fresh=fresh,
        )
        try:
            cf_stats = bootstrap_companyfacts(
                conn,
                fetched_at=cf_ctx.fetched_at,
                run_id=cf_ctx.run_id,
                only_ciks=filer_ciks,
            )
            finish_run(conn, cf_ctx.run_id, "succeeded", cf_stats)
        except Exception:
            _finish_run_safely(cf_ctx.run_id, "failed", {})
            raise
        typer.echo(f"companyfacts: {cf_stats} (run_id={cf_ctx.run_id})")

        sub_ctx = start_or_resume_run(
            conn,
            job="submissions",
            only_ciks=filer_ciks,
            limit=None,
            force_fresh=fresh,
        )
        try:
            sub_stats = bootstrap_submissions(
                conn,
                fetched_at=sub_ctx.fetched_at,
                run_id=sub_ctx.run_id,
                only_ciks=filer_ciks,
            )
            finish_run(conn, sub_ctx.run_id, "succeeded", sub_stats)
        except Exception:
            _finish_run_safely(sub_ctx.run_id, "failed", {})
            raise
        typer.echo(f"submissions: {sub_stats} (run_id={sub_ctx.run_id})")


if __name__ == "__main__":
    app()
