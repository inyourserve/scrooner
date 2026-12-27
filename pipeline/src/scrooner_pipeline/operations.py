"""Read-only operational snapshot and alert evaluation for Day 10.

This module consolidates existing durable pipeline evidence: collector run
records, per-layer dead letters, source/stage freshness, duration, and row
statistics. It does not create a parallel source of truth or mutate pipeline
state. The CLI in ``jobs/operations.py`` makes failed/stale state visible
without ad-hoc SQL and can exit non-zero for an external scheduler/alert.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import csv
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import os
from collections.abc import Mapping
from typing import Iterable
from numbers import Number

import psycopg

from scrooner_pipeline.collector.logs import RunRecord, get_recent_runs
from scrooner_pipeline.fsn_store import expectation


@dataclass(frozen=True)
class FreshnessTarget:
    source: str
    timestamp_sql: str
    row_count_sql: str
    maximum_age: timedelta
    # No timestamp yet: reported as a warning instead of an alert (state "warn_only").
    warn_until_first: bool = False


FRESHNESS_TARGETS = (
    FreshnessTarget(
        # The list of registrants the collector knows. Nothing refreshed it from 2026-08-13 (it was a hand-run
        # command), so successor registrants created since were never discovered (doc 02, 2026-12-27).
        # The timestamp is the last accepted refresh (collector/universe.py), not collected_at: the August rows have
        # one already. Warn-only until the first accepted refresh exists, red after 8 days from then on.
        "company_universe",
        "select max(finished_at) from raw.collector_runs where job = 'company_universe' and status = 'succeeded'",
        "select count(*) from raw.company_universe",
        timedelta(days=8),
        warn_until_first=True,
    ),
    FreshnessTarget(
        "sec_companyfacts",
        "select max(fetched_at) from raw.sec_companyfacts",
        "select count(*) from raw.sec_companyfacts",
        timedelta(days=7),
    ),
    FreshnessTarget(
        "sec_submissions",
        "select max(fetched_at) from raw.sec_submissions",
        "select count(*) from raw.sec_submissions",
        timedelta(days=7),
    ),
    FreshnessTarget(
        "filing_index",
        # Fixed 2026-09-08 -- this used to be max(collected_at) from
        # raw.sec_filing_documents itself, which only advances when a
        # genuinely NEW filing is inserted (collector/filings.py's own
        # ON CONFLICT DO NOTHING design -- unlike sec_companyfacts/
        # sec_submissions below, which DO UPDATE every scoped CIK's row
        # on every run, so their own fetched_at always advances
        # regardless of whether the content changed). A real day with
        # zero genuinely-new filings (confirmed live: 2026-09-07/08 both
        # showed considered=1666, new=0) is a normal, correct outcome,
        # not staleness -- but the old measurement couldn't tell that
        # apart from the job never having run at all. Tracking the last
        # SUCCESSFUL run instead of the last NEW row fixes that.
        "select max(finished_at) from raw.collector_runs where job = 'incremental' and status = 'succeeded'",
        "select count(*) from raw.sec_filing_documents",
        timedelta(hours=72),
    ),
    FreshnessTarget(
        # Added 2026-09-09 -- catches the exact class of bug found live via
        # a real user report (Etsy showing blank quarterly revenue): raw.
        # sec_filing_documents kept advancing daily via scrooner-incremental,
        # but nothing reran the Normalizer's identity stage that turns a raw
        # filing into a core.filing row, so core.filing silently lagged raw
        # by over a week with zero alert. This target is a direct proxy for
        # "is the Normalizer keeping pace with new SEC filings" -- if
        # core.filing's newest row is more than a few days old, either SEC
        # published nothing (rare, checked against raw below) or the
        # Normalizer isn't running. 4 days (not 72h like filing_index) gives
        # slack for a real weekend + Monday SEC processing lag.
        # 2026-11-10: measured from when a filing row was ingested (created_at, set once and never
        # rewritten by a re-normalize), not from its filing_date. filing_date is a calendar date
        # read as midnight, and the gate runs after midnight UTC: on Monday night Friday's filings
        # are the newest (Monday's index is not final yet), so run 42712874321 alerted at
        # 4 days 53 minutes although Friday's filings had been ingested on Saturday (2.3 days
        # earlier). 5 days covers a weekend plus a Monday holiday.
        "normalizer_backlog",
        "select max(created_at) from core.filing",
        "select count(*) from core.filing",
        timedelta(days=5),
    ),
    FreshnessTarget(
        # Same shape, one stage further downstream -- catches the case
        # where core.filing itself is current (identity ran) but
        # resolve-facts/calculate never got rerun for the new filings, so
        # canonical_fact's own newest resolution timestamp lags. This is
        # the actual missing link the Etsy bug traced to (derive-q4/
        # derive-interim-quarters + resolve-facts hadn't run population-wide
        # since 2026-08-25, 2+ weeks stale, with zero alert until now).
        "mapper_backlog",
        "select max(resolved_at) from analytics.canonical_fact",
        "select count(*) from analytics.canonical_fact",
        timedelta(days=4),
    ),
    FreshnessTarget(
        "market_prices",
        "select max(bar_timestamp) from core.market_price_alpaca",
        "select count(*) from core.market_price_alpaca",
        timedelta(hours=96),
    ),
    FreshnessTarget(
        "derived_metrics",
        "select max(data_as_of) from analytics.metric_value",
        "select count(*) from analytics.metric_value",
        timedelta(days=7),
    ),
)

# A repeat of the same cik within this many days (either side) is not "transient".
TRANSIENT_REPEAT_DAYS = 7
# Row-level condition on analytics.mapper_error aliased e. Transient = the probe's own
# TransientSecError class, or the older raw httpx 429/5xx HTTPStatusError message.
# A NULL cik can never be shown isolated (o.cik = NULL matches nothing, which used to hide it), so it is never transient.
MAPPER_TRANSIENT_CONDITION = f"""e.stage = 'filing_line_evidence'
    and e.cik is not null
    and (e.error_type = 'TransientSecError'
         or (e.error_type = 'HTTPStatusError' and e.message ~ (chr(39) || '(429|5[0-9][0-9]) ')))
    and not exists (
        select 1 from analytics.mapper_error o
        where o.cik = e.cik and o.id <> e.id
          and o.occurred_at between e.occurred_at - interval '{TRANSIENT_REPEAT_DAYS} days'
                                and e.occurred_at + interval '{TRANSIENT_REPEAT_DAYS} days')"""

DEAD_LETTER_QUERIES = {
    # "collector" excludes NotInBulkArchive -- found live 2026-09-10: it's
    # the ONLY error_type raw.collector_errors has ever recorded (97/97
    # historical rows), a benign, expected condition (a CIK genuinely
    # absent from that day's companyfacts.zip snapshot -- new registrants,
    # edge-of-index-rebuild timing), not a pipeline bug. Someone had
    # already been manually resolving these (82/97 resolved as of this
    # finding) but gaps in that manual triage left the daily
    # "Enforce freshness and dead-letter health" gate alert-failing for
    # 8+ CONSECUTIVE days (2026-09-02 through 2026-09-09) on pure noise,
    # even though the actual pipeline work underneath mostly kept
    # succeeding -- classic alert fatigue, see EXPECTED_MISS_QUERIES below
    # for where this count still surfaces (visibility, never alerting).
    "collector": "select count(*) from raw.collector_errors where not resolved and error_type != 'NotInBulkArchive'",
    "normalizer": "select count(*) from core.normalizer_error where not resolved",
    # "mapper" excludes a transient SEC HTTP failure of the filing-line evidence probe that
    # is not repeated for the same cik (see MAPPER_TRANSIENT_CONDITION). Found live 2026-11-21:
    # one 503 on FilingSummary.xml (id 134) failed the nightly gate 11-17..20. Everything
    # else (other stages, other error classes, repeats) stays zero tolerance.
    "mapper": f"select count(*) from analytics.mapper_error e where not e.resolved and not ({MAPPER_TRANSIENT_CONDITION})",
}

# Known-benign dead-letter categories, tracked for visibility but
# deliberately excluded from DEAD_LETTER_QUERIES/evaluate_alerts -- any
# OTHER collector error_type (something new, never seen before) still
# alerts with zero tolerance via DEAD_LETTER_QUERIES above.
EXPECTED_MISS_QUERIES = {
    "collector_not_in_bulk_archive": (
        "select count(*) from raw.collector_errors where not resolved and error_type = 'NotInBulkArchive'"
    ),
    "mapper_transient_sec_http": (
        f"select count(*) from analytics.mapper_error e where not e.resolved and ({MAPPER_TRANSIENT_CONDITION})"
    ),
}


# FSN freshness (report-only unless the alert flag is on; the FSN nightly stage is still off,
# so a green run proves only the old path). Cohort = the ranked top-1,000 minus the excluded rows
# of doc/data-moat/team/top1000/shards.csv (the cohort source the certifier and fsn loader use).
# The measure is MISSING FILINGS: core.filing 10-K/10-Q filed since FSN_FRESHNESS_SINCE with no
# fsn.filing of the same accession, by age since filing (one missing filing is one, not "a company").
# Filings whose period lies in a company's 'exclude' history window are another entity's and never
# count. Predecessor-CIK filings are not counted (they are owned through core.company_history_source).
FSN_FRESHNESS_SINCE = date(2015, 1, 1)
FSN_FRESHNESS_STATEMENT_TIMEOUT = "30s"
SHARDS_CSV = (
    Path(__file__).resolve().parents[3] / "doc/data-moat/team/top1000/shards.csv"
)
FSN_AGE_BUCKETS = ("le_1d", "d2_30", "d31_90", "gt_90")

FSN_MISSING_FILINGS_SQL = """
select f.company_id, f.accession_number, f.form, f.period_of_report, f.filing_date,
       (%(today)s::date - f.filing_date) as age_days
from core.filing f
where f.company_id = any(%(ids)s)
  and f.form in ('10-K', '10-Q')
  and f.filing_date >= %(since)s
  and not exists (select 1 from fsn.filing x where x.accession = f.accession_number)
  and not exists (select 1 from core.company_history_source h
                  where h.company_id = f.company_id and h.relation = 'exclude'
                    and f.period_of_report between h.valid_from and h.valid_to)
  {no_xbrl}
order by f.company_id, f.filing_date, f.accession_number
"""

FSN_FRESHNESS_SQL = """
with cohort as (select unnest(%(ids)s::bigint[]) as company_id),
fsn_newest as (select x.company_id, max(x.filed) as fsn_newest
               from fsn.filing x where x.company_id = any(%(ids)s) and x.form in ('10-K', '10-Q')
               group by x.company_id),
core_newest as (select f.company_id, max(f.filing_date) as core_newest
                from core.filing f where f.company_id = any(%(ids)s) and f.form in ('10-K', '10-Q')
                group by f.company_id)
select (select count(*) from cohort),
       count(*) filter (where n.core_newest > coalesce(x.fsn_newest, date '1900-01-01')),
       max(n.core_newest - x.fsn_newest) filter (where n.core_newest > x.fsn_newest)
from core_newest n left join fsn_newest x using (company_id)
"""
FSN_STAGE_TEXT = {
    "off": "off (nothing built or written)",
    "build": "build (filings fetched and converted; nothing loaded or written)",
    "load": "load (fsn.* loaded; no canonical value written)",
    "write": "write (tag-mapped companies are written; a company is skipped by the old path only after its write committed)",
}


def fsn_freshness_note(env: Mapping[str, str] | None = None) -> str:
    """The note reads the stage the job was given (FSN_NIGHTLY_STAGE, HYBRID_NEW_PATH), never a fixed claim."""
    e = os.environ if env is None else env
    raw = (e.get("FSN_NIGHTLY_STAGE") or "").strip().lower()
    if not raw:
        stage = "unknown (FSN_NIGHTLY_STAGE is not set in this job, so this report cannot say)"
    else:
        stage = FSN_STAGE_TEXT.get(raw, f"unrecognised value {raw!r}")
    hybrid = (e.get("HYBRID_NEW_PATH") or "off").strip().lower()
    return (
        "FSN freshness is report-only unless --fsn-freshness-alert is set. "
        f"FSN nightly stage: {stage}; HYBRID_NEW_PATH: {hybrid}. "
        "Cohort is the ranked top-1,000 (shards.csv, excluded rows removed); missing_filings counts core "
        "10-K/10-Q filings since 2015-01-01 with no fsn.filing accession, by age since filing."
    )


def load_fsn_cohort_ids(path: Path = SHARDS_CSV) -> list[int]:
    """company_ids of the ranked cohort: shards.csv rows with a blank `excluded` column."""
    with path.open(newline="") as fh:
        return sorted(
            {
                int(r["company_id"])
                for r in csv.DictReader(fh)
                if r.get("company_id") and not (r.get("excluded") or "").strip()
            }
        )


def age_bucket(age_days: int) -> str:
    if age_days <= 1:
        return "le_1d"
    if age_days <= 30:
        return "d2_30"
    if age_days <= 90:
        return "d31_90"
    return "gt_90"


def bucket_missing_filings(rows: Iterable[tuple]) -> dict[str, int]:
    """rows: (company_id, accession, form, period, filed, age_days) -> counts by FSN_AGE_BUCKETS."""
    counts = dict.fromkeys(FSN_AGE_BUCKETS, 0)
    for r in rows:
        counts[age_bucket(int(r[5]))] += 1
    return counts


def fetch_fsn_missing_filings(
    conn: psycopg.Connection, cohort_ids: list[int], today: date | None = None
) -> list[tuple]:
    """One batched, read-only query: every missing cohort filing, oldest first per company."""
    with conn.cursor() as cur:
        cur.execute(f"set statement_timeout = '{FSN_FRESHNESS_STATEMENT_TIMEOUT}'")
        try:
            no_xbrl = ""
            if _scalar(conn, "select to_regclass('ops.exception_queue')") is not None:
                no_xbrl = f"and {expectation.not_classified('f.accession_number')}"
            cur.execute(
                FSN_MISSING_FILINGS_SQL.format(no_xbrl=no_xbrl),
                {
                    "ids": cohort_ids,
                    "since": FSN_FRESHNESS_SINCE,
                    "today": today or date.today(),
                },
            )
            return cur.fetchall()
        finally:
            cur.execute("reset statement_timeout")


def load_fsn_freshness(
    conn: psycopg.Connection,
    cohort_ids: list[int] | None = None,
    today: date | None = None,
) -> dict:
    if _scalar(conn, "select to_regclass('fsn.filing')") is None:
        return {
            "available": False,
            "reason": "fsn.filing does not exist",
            "note": fsn_freshness_note(),
        }
    if cohort_ids is None:
        try:
            cohort_ids = load_fsn_cohort_ids()
        except OSError as exc:
            return {
                "available": False,
                "reason": f"cohort source unreadable: {exc}",
                "note": fsn_freshness_note(),
            }
    with conn.cursor() as cur:
        cur.execute(f"set statement_timeout = '{FSN_FRESHNESS_STATEMENT_TIMEOUT}'")
        try:
            cur.execute(FSN_FRESHNESS_SQL, {"ids": cohort_ids})
            cohort, behind, lag = cur.fetchone()
        finally:
            cur.execute("reset statement_timeout")
    missing = fetch_fsn_missing_filings(conn, cohort_ids, today)
    buckets = bucket_missing_filings(missing)
    return {
        "available": True,
        "cohort_companies": int(cohort or 0),
        "companies_behind": int(behind or 0),
        "max_lag_days": int(lag) if lag is not None else 0,
        "missing_filings": len(missing),
        "missing_filings_by_age": buckets,
        "companies_with_missing": len({r[0] for r in missing}),
        "note": fsn_freshness_note(),
    }


@dataclass(frozen=True)
class FreshnessReading:
    source: str
    latest_at: datetime | None
    row_count: int
    maximum_age: timedelta
    warn_until_first: bool = False

    def age(self, now: datetime) -> timedelta | None:
        if self.latest_at is None:
            return None
        timestamp = self.latest_at
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return now - timestamp.astimezone(timezone.utc)

    def state(self, now: datetime) -> str:
        age = self.age(now)
        if age is None and self.warn_until_first:
            return "warn_only"
        if age is None or self.row_count == 0:
            return "missing"
        return "stale" if age > self.maximum_age else "fresh"


@dataclass(frozen=True)
class OperationalSnapshot:
    generated_at: datetime
    freshness: tuple[FreshnessReading, ...]
    dead_letters: dict[str, int]
    recent_runs: tuple[RunRecord, ...]
    # Visibility-only counterpart to dead_letters -- see EXPECTED_MISS_QUERIES.
    # Never fed into evaluate_alerts(); defaulted so existing callers/tests
    # that don't care about this don't need to pass it.
    expected_misses: dict[str, int] = field(default_factory=dict)
    # FSN-vs-core.filing lag (load_fsn_freshness); alerts only when fsn_alert_enabled.
    fsn_freshness: dict | None = None
    fsn_alert_enabled: bool = False


def _scalar(conn: psycopg.Connection, sql: str):
    with conn.cursor() as cur:
        cur.execute(sql)
        row = cur.fetchone()
        return row[0] if row else None


def load_operational_snapshot(
    conn: psycopg.Connection,
    now: datetime | None = None,
    run_limit: int = 50,
    fsn_alert_enabled: bool = False,
    fsn_cohort_ids: list[int] | None = None,
) -> OperationalSnapshot:
    generated_at = now or datetime.now(timezone.utc)
    freshness = tuple(
        FreshnessReading(
            source=target.source,
            latest_at=_scalar(conn, target.timestamp_sql),
            row_count=int(_scalar(conn, target.row_count_sql) or 0),
            maximum_age=target.maximum_age,
            warn_until_first=target.warn_until_first,
        )
        for target in FRESHNESS_TARGETS
    )
    dead_letters = {
        layer: int(_scalar(conn, sql) or 0)
        for layer, sql in DEAD_LETTER_QUERIES.items()
    }
    expected_misses = {
        layer: int(_scalar(conn, sql) or 0)
        for layer, sql in EXPECTED_MISS_QUERIES.items()
    }
    return OperationalSnapshot(
        generated_at=generated_at,
        freshness=freshness,
        dead_letters=dead_letters,
        recent_runs=tuple(get_recent_runs(conn, limit=run_limit)),
        expected_misses=expected_misses,
        fsn_freshness=load_fsn_freshness(conn, fsn_cohort_ids),
        fsn_alert_enabled=fsn_alert_enabled,
    )


def _row_counts(stats: dict) -> dict[str, float]:
    row_words = (
        "row",
        "stored",
        "inserted",
        "upserted",
        "company",
        "filing",
        "object",
        "downloaded",
    )
    return {
        key: float(value)  # type: ignore[arg-type]  # Number is narrowed by isinstance; keep exact behaviour
        for key, value in stats.items()
        if isinstance(value, Number)
        and not isinstance(value, bool)
        and any(word in key.lower() for word in row_words)
    }


def _drop_explained_by_unchanged(stats: dict) -> bool:
    """True when every considered item was either stored or skipped as
    byte-identical to what is already stored, with no errors.

    The companyfacts collector skips a company whose payload is unchanged
    (dedupe, since 2026-10-31). Re-collecting the same companies a second time
    then legitimately stores 0: run 311 (2026-11-02) re-indexed the same SEC day
    as run 308 (2026-10-30 again: 0 new, 2,318 already known), so its 1,051
    companies were all unchanged, and `stored` read 214 -> 0."""
    considered = stats.get("considered")
    unchanged = stats.get("unchanged_skipped")
    if not isinstance(considered, Number) or not isinstance(unchanged, Number):
        return False
    stored = stats.get("stored", 0)
    errors = stats.get("errors", 0)
    return errors == 0 and stored + unchanged == considered


def row_count_anomalies(
    runs: tuple[RunRecord, ...], now: datetime | None = None
) -> list[str]:
    """Compare the latest two successful runs with identical job/scope.

    With `now`, only a pair whose newer run started in the last 24 hours is
    compared: an old pair otherwise re-alerts on every snapshot until it scrolls
    out of the recent-runs window (the 2026-11-02 pair failed the nightly
    refresh on 11-02, 11-03, 11-04 and 11-05)."""
    grouped: dict[tuple[str | None, str | None], list[RunRecord]] = {}
    for run in runs:
        if run.status == "succeeded":
            grouped.setdefault((run.job, run.params_key), []).append(run)

    cutoff = now - timedelta(hours=24) if now is not None else None
    alerts: list[str] = []
    for (job, params_key), matching in grouped.items():
        matching.sort(key=lambda run: run.started_at, reverse=True)
        if len(matching) < 2:
            continue
        current, previous = matching[:2]
        if cutoff is not None:
            started = (
                current.started_at
                if current.started_at.tzinfo
                else current.started_at.replace(tzinfo=timezone.utc)
            )
            if started < cutoff:
                continue
        current_counts = _row_counts(current.stats)
        previous_counts = _row_counts(previous.stats)
        explained = _drop_explained_by_unchanged(current.stats)
        for key in sorted(current_counts.keys() & previous_counts.keys()):
            before, after = previous_counts[key], current_counts[key]
            if before <= 0:
                continue
            if key == "stored" and explained and after < before:
                continue
            ratio = after / before
            if ratio < 0.5 or ratio > 2:
                alerts.append(
                    f"row_count_anomaly:{job or 'unknown'}:{params_key or 'unknown'}:{key}:{before:g}->{after:g}"
                )
    return alerts


def evaluate_alerts(snapshot: OperationalSnapshot) -> list[str]:
    now = snapshot.generated_at
    alerts = [
        f"freshness_{reading.state(now)}:{reading.source}"
        for reading in snapshot.freshness
        if reading.state(now) not in ("fresh", "warn_only")
    ]
    alerts.extend(
        f"unresolved_dead_letters:{layer}:{count}"
        for layer, count in sorted(snapshot.dead_letters.items())
        if count
    )

    recent_failure_cutoff = now - timedelta(hours=24)
    stale_heartbeat_cutoff = now - timedelta(hours=2)
    latest_success_by_scope: dict[tuple[str | None, str | None], datetime] = {}
    for run in snapshot.recent_runs:
        if run.status != "succeeded":
            continue
        completed_at = run.finished_at or run.started_at
        completed_at = (
            completed_at
            if completed_at.tzinfo
            else completed_at.replace(tzinfo=timezone.utc)
        )
        key = (run.job, run.params_key)
        latest_success_by_scope[key] = max(
            completed_at, latest_success_by_scope.get(key, completed_at)
        )

    for run in snapshot.recent_runs:
        started_at = (
            run.started_at
            if run.started_at.tzinfo
            else run.started_at.replace(tzinfo=timezone.utc)
        )
        failed_at = run.finished_at or run.started_at
        failed_at = (
            failed_at if failed_at.tzinfo else failed_at.replace(tzinfo=timezone.utc)
        )
        heartbeat = run.heartbeat_at or run.started_at
        heartbeat = (
            heartbeat if heartbeat.tzinfo else heartbeat.replace(tzinfo=timezone.utc)
        )
        recovered_at = latest_success_by_scope.get((run.job, run.params_key))
        if (
            run.status == "failed"
            and started_at >= recent_failure_cutoff
            and (recovered_at is None or recovered_at <= failed_at)
        ):
            alerts.append(f"recent_failed_run:{run.id}:{run.job or 'unknown'}")
        if run.status == "running" and heartbeat < stale_heartbeat_cutoff:
            alerts.append(f"stuck_run:{run.id}:{run.job or 'unknown'}")

    alerts.extend(row_count_anomalies(snapshot.recent_runs, now=now))
    fsn = snapshot.fsn_freshness
    if snapshot.fsn_alert_enabled and fsn and fsn.get("companies_behind"):
        alerts.append(
            f"fsn_behind_core:{fsn['companies_behind']}:max_lag_days={fsn['max_lag_days']}"
        )
    return alerts


def evaluate_warnings(snapshot: OperationalSnapshot) -> list[str]:
    """Visible in the report, never failing the gate."""
    return [
        f"freshness_warn_only:{reading.source}: no accepted refresh exists yet, so this check cannot fail"
        for reading in snapshot.freshness
        if reading.state(snapshot.generated_at) == "warn_only"
    ]


def snapshot_as_dict(snapshot: OperationalSnapshot) -> dict:
    alerts = evaluate_alerts(snapshot)
    return {
        "status": "alert" if alerts else "ok",
        "generated_at": snapshot.generated_at.isoformat(),
        "alerts": alerts,
        "warnings": evaluate_warnings(snapshot),
        "freshness": [
            {
                "source": reading.source,
                "state": reading.state(snapshot.generated_at),
                "latest_at": reading.latest_at.isoformat()
                if reading.latest_at
                else None,
                "age_hours": round(age.total_seconds() / 3600, 2)
                if (age := reading.age(snapshot.generated_at)) is not None
                else None,
                "target_hours": reading.maximum_age.total_seconds() / 3600,
                "row_count": reading.row_count,
            }
            for reading in snapshot.freshness
        ],
        "dead_letters": snapshot.dead_letters,
        "expected_misses": snapshot.expected_misses,
        "fsn_freshness": snapshot.fsn_freshness,
        "recent_runs": [
            {
                "run_id": run.id,
                "job": run.job,
                "scope": run.params_key,
                "status": run.status,
                "started_at": run.started_at.isoformat(),
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                "duration_seconds": run.duration_seconds,
                "stats": run.stats,
            }
            for run in snapshot.recent_runs
        ],
    }
