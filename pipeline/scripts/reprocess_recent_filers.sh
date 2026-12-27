#!/usr/bin/env bash
# bash, not zsh (fixed 2026-09-14) -- unlike pipeline/scripts/backfill_*.sh
# (manual-only, dev-machine-only), THIS script is wired into
# .github/workflows/pipeline-refresh.yml and runs on GitHub's Ubuntu
# runners, which don't have zsh installed by default. `#!/bin/zsh`
# silently broke every single scheduled run since this file landed on
# main -- "cannot execute: required file not found" (exec() failing to
# find the shebang interpreter) -- caught live 2026-09-14 via the exact
# freshness alert this script exists to prevent (`normalizer_backlog`
# going stale, because the thing meant to keep it fresh never actually
# ran). No zsh-specific syntax is used below, so bash runs it unchanged.
# Incremental Normalizer + Mapper reprocessing for recently-filed companies
# (added 2026-09-09). Closes a real, confirmed gap: `scrooner-incremental`
# only ever wrote NEW filing metadata + companyfacts/submissions into `raw`
# -- nothing downstream ever reran the Normalizer's derive-interim-quarters/
# derive-q4 or the Mapper's resolve/calculate chain for those companies, so
# a company's `core`/`analytics` data could silently go stale forever after
# its first full-population pass. Found live investigating a real user
# report (Etsy showing blank quarterly revenue) -- the last full-population
# derive/resolve/calculate run was 2026-08-25; every quarter filed since
# then for any company was invisible past `raw` until this script existed.
#
# Scope: companies with a core.filing row filed in the last N days
# (default 10, matching jobs/incremental.py's own _most_recent_published_
# day lookback convention) -- cheap (usually a few hundred CIKs/day, not
# the full ~5,200-company population) and safe to run daily. Every stage
# below is idempotent (delete-then-reinsert per company, per this
# project's own documented discipline) so a company with nothing new is
# harmless work, not a correctness risk.
#
# Order matters and mirrors jobs/normalize.py's `golden` command plus the
# Mapper stages each module's own docstring says must follow resolve-facts:
# identity -> periods -> units -> facts -> dedupe -> restatements -> conflict-latest-filed ->
# derive-interim-quarters -> derive-q4 -> resolve-facts ->
# resolve-concept-fallbacks -> calculate -> growth -> ttm-returns ->
# calculate-expanded-metrics -> calculate-piotroski -> calculate-quality-flags
# -> calculate-reconciliation -> calculate-tax-reconciliation ->
# calculate-fcf-growth -> calculate-dividend-streak.
# resolve-statement-fallbacks is deliberately excluded -- it's always
# population-wide, set-based SQL (see its own CLI docstring), too heavy to
# run daily for a handful of companies; that one stays on its existing
# manual/periodic cadence.
set -e
# REPROCESS_PATH_PREFIX is a test seam only (puts a stand-in `uv` ahead of a real one).
export PATH="${REPROCESS_PATH_PREFIX:+$REPROCESS_PATH_PREFIX:}/opt/homebrew/opt/libxslt/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:$PATH"
# Overall wall-clock budget clock (added 2026-10-19): started before any DB work.
SCRIPT_START=$SECONDS
# Resolve this script's own directory BEFORE changing directory: CI invokes it as
# a relative path (pipeline/scripts/reprocess_recent_filers.sh) from the repo
# root, and after the cd below a relative $0 no longer resolves. Sourcing the
# shard helper via $0 after the cd broke the whole nightly refresh on 2026-10-12
# ("lib/sharded.sh: No such file or directory", 3 minutes in).
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR/.."
# shellcheck source=lib/sharded.sh
source "$SCRIPT_DIR/lib/sharded.sh"
# Lets the unit test prove the helper resolves under CI's exact invocation
# without touching a database.
if [ -n "${REPROCESS_SOURCE_CHECK:-}" ]; then
  declare -F run_sharded >/dev/null && echo "SOURCED_OK"
  exit 0
fi

LOOKBACK_DAYS="${1:-10}"

# Status refresh (added 2026-10-02, by direct request -- "manage this list
# daily... because some company status may be changed"). core.company.status
# was computed once and never kept current -- `company_master/status.py`'s
# `update-status` existed but was wired into nothing recurring. This matters
# for more than freshness in the abstract: the $CIKS query just below this
# block ALREADY filters `c.status = 'active'`, so a stale status silently
# changes which companies this whole script (and every population-wide job
# that scopes to status='active', including mapper/ttm.py's TTM returns and
# mapper/revenue_resolvers/) ever sees -- the same root shape as the real,
# already-documented 2026-09-02 incident where 222 active companies sat
# mislabeled `delisted` for days.
#
# Deliberately NARROW, not "any filing in the lookback window" -- an
# unrestricted identity pass over every recent filer is the EXACT shape that
# already blew this script's own 90-minute job timeout once (2026-09-19,
# 2,494 unfiltered CIKs). The real delisting signal, a Form 15/15F-family
# filing, is rare (2 CIKs in a live 10-day check, not thousands) and never a
# 10-K/10-Q, so it would never appear in $CIKS's own form-filtered list below
# -- a company whose last-ever filing is a Form 15 would otherwise never get
# re-checked by anything recurring. `status.py`'s own DEREGISTRATION_FORMS
# constant is reused directly here, not re-derived, so this can never drift
# out of sync with what update-status itself actually checks for.
# Companies whose status must not be written by this run (NIGHTLY_STATUS_NULL_INGEST): no status yet, and stale or
# unknown ones brought back by a new report. They get identity and facts; update-status runs --dry-run for them.
HELD_STATUS_FILE=$(mktemp)
DELISTING_CIKS=$(LOOKBACK_DAYS="$LOOKBACK_DAYS" uv run python3 - <<'PY'
import os
import psycopg
from scrooner_pipeline.common.config import settings
from scrooner_pipeline.company_master.status import (
    DEREGISTRATION_FORMS,
    QUALIFYING_FORMS,
    REGISTERED_FUND_REPORT_FORMS,
    SUCCESSOR_NOTICE_FORMS,
)
conn = psycopg.connect(settings.database_url)
cur = conn.cursor()
# Second and third branches (2026-12-27): a 'delisted' company is in no other
# selection below (all require status='active'), so a later report or successor
# notice would never be looked at again; a fund report changes an active one.
cur.execute(
    """
    select d.cik
    from raw.sec_filing_documents d
    where d.filing_date >= current_date - make_interval(days => %(days)s)
      and d.form = any(%(deregistration)s)
    union
    select d.cik
    from raw.sec_filing_documents d
    join core.company c on c.cik = d.cik
    where d.filing_date >= current_date - make_interval(days => %(days)s)
      and c.status = 'delisted'
      and d.form = any(%(resumed)s)
    union
    select d.cik
    from raw.sec_filing_documents d
    join core.company c on c.cik = d.cik
    where d.filing_date >= current_date - make_interval(days => %(days)s)
      and d.form = any(%(fund)s)
    """,
    {
        "days": int(os.environ["LOOKBACK_DAYS"]),
        "deregistration": list(DEREGISTRATION_FORMS),
        "resumed": list(QUALIFYING_FORMS | SUCCESSOR_NOTICE_FORMS),
        "fund": list(REGISTERED_FUND_REPORT_FORMS),
    },
)
print(','.join(r[0] for r in cur.fetchall()))
PY
)

if [ -n "$DELISTING_CIKS" ]; then
  N_DELISTING=$(echo "$DELISTING_CIKS" | tr ',' '\n' | wc -l | tr -d ' ')
  echo "reprocess_recent_filers: ${N_DELISTING} companies with a status-changing filing (Form 15 family, fund report, or a report/successor notice while delisted) in the last ${LOOKBACK_DAYS} days -- ensuring it's normalized before the status check"
  uv run scrooner-normalize identity --ciks "$DELISTING_CIKS"
fi

HELD_RECHECK_CIKS=$(LOOKBACK_DAYS="$LOOKBACK_DAYS" uv run python3 - <<'PY'
import os
import psycopg
from scrooner_pipeline.common.config import settings
from scrooner_pipeline.common.nightly_switches import STATUS_NULL_INGEST, switch_on
from scrooner_pipeline.company_master.status import (
    HELD_RECHECK_STATUSES,
    QUALIFYING_FORMS,
    SUCCESSOR_NOTICE_FORMS,
)
if switch_on(STATUS_NULL_INGEST):
    conn = psycopg.connect(settings.database_url)
    rows = conn.execute(
        """
        select distinct d.cik
        from raw.sec_filing_documents d
        join core.company c on c.cik = d.cik
        where d.filing_date >= current_date - make_interval(days => %(days)s)
          and c.status = any(%(held)s)
          and d.form = any(%(resumed)s)
        """,
        {
            "days": int(os.environ["LOOKBACK_DAYS"]),
            "held": list(HELD_RECHECK_STATUSES),
            "resumed": list(QUALIFYING_FORMS | SUCCESSOR_NOTICE_FORMS),
        },
    ).fetchall()
    print(','.join(r[0] for r in rows))
PY
)
if [ -n "$HELD_RECHECK_CIKS" ]; then
  echo "$HELD_RECHECK_CIKS" | tr ',' '\n' >> "$HELD_STATUS_FILE"
  uv run scrooner-normalize identity --ciks "$HELD_RECHECK_CIKS"
fi

# Sourced from raw.sec_filing_documents, NOT core.filing -- core.filing only
# exists once the Normalizer's identity stage has already run for a CIK, so
# scoping off of it would silently exclude exactly the companies this
# script exists to catch up (confirmed live 2026-09-09: core.filing's own
# max filing_date lagged raw's by ~1 week, and 2,660 active CIKs had a raw
# filing in the last 10 days with zero core.filing awareness of it yet).
#
# form IN (10-K/10-K/A/10-Q/10-Q/A) -- added 2026-09-19, closing a real,
# confirmed scoping bug: an unfiltered version pulled EVERY CIK with ANY
# raw filing in the window (2,494 on 2026-09-18), but every stage this
# script runs (Normalizer identity/periods/facts/derive-quarters, Mapper
# resolve/calculate) only ever consumes companyfacts/XBRL data, which only
# 10-K/10-Q filings carry -- Form 4/144/3/8-K (97% of that 2,494) file no
# new XBRL fact at all and gained nothing from being reprocessed. Checked
# live before narrowing: the same 10-day window has only 146 real 10-K/
# 10-K/A/10-Q/10-Q/A filers, matching this script's own docstring
# assumption ("usually a few hundred CIKs/day") that the unfiltered
# version had silently broken.
# Consequence of the unfiltered scope: "normalize identity" alone took 63
# minutes for 2,494 CIKs, blowing the whole 90-minute job timeout before
# ever reaching a Mapper stage -- meaning new quarterly filings had NOT
# been reprocessed into core/analytics for 5+ consecutive days (2026-09-15
# through 09-19, all "cancelled" on the job timeout annotation), which is
# why the company page was showing recent quarters as blank cells.
#
# The Python below is fed through a quoted heredoc ('PY'), never an inline
# `python3 -c "..."` string: a double quote inside a comment in that string
# ('("usually a few hundred CIKs/day")') silently ended the bash string early,
# so python only ever received the code up to that comment -- it connected,
# never ran the query, exited 0, and this script reported "no companies" on
# every scheduled run from 2026-09-19 until 2026-09-27.
# The 10-K/10-Q cohort uses its own, shorter window (2026-10-23). The 10-day window reselected
# every company that filed in the last 10 days on every night, so each company was deduped and
# re-derived up to ten times; in earnings season that is 300+ companies a night, and dedupe,
# derive-interim-quarters and derive-q4 each hit their 30-minute caps (OBSERVED 2026-10-23, 327
# companies). The backlog branch below still catches any filing a failed night skipped, and the
# Form 15 check keeps the full LOOKBACK_DAYS window.
FILER_LOOKBACK_DAYS="${FILER_LOOKBACK_DAYS:-4}"
QUEUE_STATE=$(mktemp)
CIKS=$(LOOKBACK_DAYS="$FILER_LOOKBACK_DAYS" DELISTING_CIKS="$DELISTING_CIKS" HELD_STATUS_FILE="$HELD_STATUS_FILE" QUEUE_STATE_FILE="$QUEUE_STATE" ELAPSED_SECS=$((SECONDS - SCRIPT_START)) uv run python3 - <<'PY'
import os
import psycopg
from scrooner_pipeline.common.config import settings
from scrooner_pipeline.common.nightly_switches import STATUS_NULL_INGEST, reprocess_forms, switch_on
from scrooner_pipeline.company_master.status import SELECTABLE_STATUSES
from scrooner_pipeline.normalizer.reprocess_queue import select_for_run
conn = psycopg.connect(settings.database_url)
cur = conn.cursor()
cur.execute("set statement_timeout = '300s'")
cur.execute(
    """
    select distinct d.cik
    from raw.sec_filing_documents d
    join core.company c on c.cik = d.cik
    where d.filing_date >= current_date - make_interval(days => %(days)s)
      and (c.status = any(%(selectable)s) or (c.status is null and %(null_status)s))
      and d.form = any(%(periodic)s)
      -- Only filings with work left (2026-11-10). The window is counted in calendar days, so a
      -- Monday night re-selected every Thursday/Friday filer the Friday-Sunday runs had already
      -- done: run 42712874321 took 1,017 companies, of which about 73 percent already had their
      -- filing's facts, and ran out of its 7,000s budget (7,074s), skipping six map stages.
      -- (No percent sign in this SQL, not even in a comment: psycopg reads it as a placeholder,
      -- which failed the nightly 2026-11-12..15 with "incomplete placeholder".)
      -- Selected: the filing's facts are not in core.fact yet (companyfacts lags the index by a
      -- day or two), or they arrived in the last 48 hours, so a night that skipped stages for a
      -- company is retried once.
      and (
        not exists (
          select 1 from core.filing f join core.fact x on x.filing_id = f.id
          where f.accession_number = d.accession_number
        )
        or exists (
          select 1 from core.filing f join core.fact x on x.filing_id = f.id
          where f.accession_number = d.accession_number
            and x.created_at >= now() - make_interval(hours => %(hours)s)
        )
      )
    union
    -- Backlog (added 2026-09-27): a company whose latest periodic report has
    -- no core.fact rows yet, although a companyfacts payload fetched
    -- after it is already in raw. The lookback above only sees the last
    -- N days, so any cron outage longer than that lost filings for good:
    -- 348 companies (Abbott, NextEra, S&P Global, Cintas' FY2026 10-K)
    -- sat at Q1 2026 after the 09-15..09-26 outages. Capped per run so
    -- a large backlog drains over a few days instead of blowing the
    -- job timeout.
    select cik from (
      select lf.cik
      from (
        select distinct on (f.company_id) f.company_id, c.cik, f.id as filing_id, f.filing_date
        from core.filing f
        join core.company c on c.id = f.company_id
        where (c.status = any(%(selectable)s) or (c.status is null and %(null_status)s))
          and f.form = any(%(periodic)s)
          and f.filing_date >= current_date - 150
        order by f.company_id, f.filing_date desc
      ) lf
      where not exists (select 1 from core.fact x where x.filing_id = lf.filing_id)
        and (select max(r.fetched_at)::date from raw.sec_companyfacts r where r.cik = lf.cik) > lf.filing_date
      order by lf.filing_date desc
      limit %(backlog)s
    ) backlog
    """,
    {
        "days": int(os.environ["LOOKBACK_DAYS"]),
        "hours": int(os.environ.get("FACTS_RETRY_HOURS", "48")),
        "backlog": int(os.environ.get("BACKLOG_LIMIT", "150")),
        "periodic": reprocess_forms(),
        "null_status": switch_on(STATUS_NULL_INGEST),
        "selectable": list(SELECTABLE_STATUSES),
    },
)
# Indexed but never normalized (2026-12-25): a periodic report in raw with no core.filing row at all, with no date
# window. How many are taken, in what order, and what is logged: normalizer/reprocess_queue.py.
selected = select_for_run(cur, [r[0] for r in cur.fetchall()])
cur.execute(
    "select cik from core.company where status is null and cik = any(%s)",
    (selected + [c for c in os.environ.get("DELISTING_CIKS", "").split(",") if c],),
)
held = os.environ.get("HELD_STATUS_FILE")
if held:
    with open(held, "a") as fh:
        fh.writelines(r[0] + "\n" for r in cur.fetchall())
print(','.join(selected))
PY
)

# Actual status refresh -- merges the 10-K/10-Q filers already selected
# above (covers "resumed real filing activity," e.g. a stale/unknown company
# going active again) with $DELISTING_CIKS (covers the Form 15 signal
# $CIKS's own form filter can never see). Runs before the early-exit below
# so a day with zero 10-K/10-Q filings but a real Form 15 filing still gets
# its status checked.
STATUS_CIKS=$(printf '%s,%s' "$CIKS" "$DELISTING_CIKS" | tr ',' '\n' | awk 'NF' | sort -u \
  | { grep -vxF -f "$HELD_STATUS_FILE" || true; } | paste -sd, -)
HELD_STATUS_CIKS=$(sort -u "$HELD_STATUS_FILE" | awk 'NF' | paste -sd, -)
rm -f "$HELD_STATUS_FILE"
if [ -n "$HELD_STATUS_CIKS" ]; then
  echo "reprocess_recent_filers: status dry run (nothing written) for companies with no status, stale or unknown: ${HELD_STATUS_CIKS}"
  WOULD=$(uv run scrooner-company-master update-status --ciks "$HELD_STATUS_CIKS" --dry-run) || WOULD="status dry run failed"
  echo "$WOULD"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    printf 'Status changes NOT applied (dry run):\n\n```\n%s\n```\n' "$WOULD" >> "$GITHUB_STEP_SUMMARY"
  fi
fi
if [ -n "$STATUS_CIKS" ]; then
  N_STATUS=$(echo "$STATUS_CIKS" | tr ',' '\n' | wc -l | tr -d ' ')
  echo "reprocess_recent_filers: refreshing status for ${N_STATUS} companies"
  uv run scrooner-company-master update-status --ciks "$STATUS_CIKS"
fi

if [ -z "$CIKS" ]; then
  echo "reprocess_recent_filers: no companies filed in the last ${LOOKBACK_DAYS} days -- nothing to do"
  exit 0
fi

N=$(echo "$CIKS" | tr ',' '\n' | wc -l | tr -d ' ')
echo "reprocess_recent_filers: ${N} companies (a periodic report filed in the last ${FILER_LOOKBACK_DAYS} days whose facts are missing or arrived in the last ${FACTS_RETRY_HOURS:-48}h, latest periodic report without facts, or an indexed one absent from core.filing)"

SHARDS="${REPROCESS_SHARDS:-4}"
echo "reprocess_recent_filers: running each stage across up to ${SHARDS} parallel shards"

# conflict-latest-filed must follow dedupe: dedupe resets the disagreeing-filings
# groups it promotes, so skipping it silently reverts them (and re-blocks Q4).
# Each stage runs across $SHARDS parallel workers on disjoint companies and is
# a barrier: every shard finishes before the next stage starts (see
# scripts/lib/sharded.sh for why this is safe, and why it is needed -- the
# single-process version exceeded its 180-minute job cap on 2026-10-10).
# A stage that exceeds STAGE_TIMEOUT_SECS (a hung shard) is killed and recorded
# here, and the run continues with the next stage; the script exits non-zero at
# the end so the failure is visible without losing the rest of the night.
export STAGE_TIMEOUT_SECS="${STAGE_TIMEOUT_SECS:-1800}"
FAILED_STAGES=""

# Overall budget (added 2026-10-19). 22 sequential stages x the 1800s stage cap
# is 11h against a 180-minute job cap, and the job was cancelled every night
# 10-13..10-17 with its logs deleted. Before each stage, if elapsed time is over
# REPROCESS_BUDGET_SECS (default 7000 = 117 min; 0 disables; 7000 + the 1800s stage cap stays under the 9000s step timeout), the remaining stages
# are skipped, named in ONE line, and the script exits non-zero. Stage caps are
# unchanged. The workflow step has timeout-minutes: 150 above this.
BUDGET_SECS="${REPROCESS_BUDGET_SECS:-7000}"
# map:split-rebase (WO-22 SB-8, 2026-10-24): a no-op that issues no query
# while rule split.event_basis@1 is off (the default); with the release pair
# on it re-bases per-share values for these CIKs before the metric stages.
TAG_LIBRARY_TIMEOUT_SECS="${TAG_LIBRARY_TIMEOUT_SECS:-1200}"
STAGES=(
  normalize:identity normalize:periods normalize:units normalize:facts normalize:dedupe
  normalize:restatements normalize:conflict-latest-filed normalize:derive-interim-quarters
  normalize:derive-q4
  map:resolve-facts map:split-rebase map:resolve-concept-fallbacks map:calculate map:growth map:ttm-returns
  map:ttm-margins map:calculate-expanded-metrics map:calculate-piotroski
  map:calculate-quality-flags map:calculate-reconciliation map:calculate-tax-reconciliation
  map:calculate-fcf-growth map:calculate-dividend-streak
  map:build-tag-library
)
# HYBRID_NEW_PATH (off by default; fsn_store/new_path.py): when on, the old-path writer commands themselves
# (scrooner-normalize / scrooner-map, GuardedGroup) leave every company on the new nightly path out of their
# --ciks, whichever entry point runs them (Ritwik's PR #12 review, 2026-11-12). The SEC ingestion stages and the
# derived metrics still run for every company. Nothing to do here: the variable reaches each command through
# the environment, and every stage below passes --ciks.
SKIPPED=""
# A metric stage reads what the normalize and resolve stages wrote. When one of those (or calculate, the base
# of the other metrics) failed or hit its cap, the metric stages are skipped: the metrics keep yesterday's
# consistent values instead of being recomputed over half-written inputs (2026-12-25, 17 nights of
# resolve-facts failing while the metric stages still ran).
UPSTREAM_FAILED=""
# NIGHTLY_METRICS=off (repo variable, set by pipeline-refresh.yml) skips the metric stages; any other value or unset runs them.
if [ "${NIGHTLY_METRICS:-}" = "off" ]; then
  echo "reprocess_recent_filers: metrics gated by NIGHTLY_METRICS=off"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    echo "Reprocess: metrics gated by NIGHTLY_METRICS=off" >> "$GITHUB_STEP_SUMMARY"
  fi
fi
for ((i = 0; i < ${#STAGES[@]}; i++)); do
  entry="${STAGES[$i]}"
  kind="${entry%%:*}"
  stage="${entry#*:}"
  elapsed=$((SECONDS - SCRIPT_START))
  if [ "$BUDGET_SECS" -gt 0 ] && [ "$elapsed" -gt "$BUDGET_SECS" ]; then
    SKIPPED="${STAGES[*]:$i}"
    echo "reprocess_recent_filers: budget exhausted (${elapsed}s > ${BUDGET_SECS}s), skipped: ${SKIPPED}" >&2
    for skipped in ${STAGES[@]:$i}; do
      echo "run_sharded: stage '${skipped#*:}' took 0s (skipped, budget exhausted)"
    done
    FAILED_STAGES="$FAILED_STAGES budget-skipped:${SKIPPED// /,}"
    break
  fi
  echo "--- $kind $stage ---"
  if [ "$entry" = "map:build-tag-library" ]; then
    # Keep the SEC Tag Library current (founder direction 2026-09-29). NOT covered
    # by the workflow's later "Rebuild XBRL tag-candidate library" step, which runs
    # a different command (build-tag-candidates); the full library rebuild is
    # manual-only (pipeline-tag-library.yml). Capped so it cannot eat the budget.
    started=$SECONDS
    rc=0
    # Only the cohort-sized stages run here (company_tags, lineage: about 9 minutes
    # for 250 companies, measured 2026-10-20). The population-wide `library` and
    # `leads` stages delete and rebuild analytics.sec_tag_library for EVERY company
    # regardless of --ciks and did not finish in 12+ minutes (first nightly after the
    # step timeout, run 39465390068); they now run as their own workflow step in the
    # operational-gate job with their own timeout and timing.
    run_capped "$TAG_LIBRARY_TIMEOUT_SECS" uv run scrooner-map build-tag-library --ciks "$CIKS" --stages company_tags,lineage || rc=$?
    echo "run_sharded: stage 'build-tag-library' took $((SECONDS - started))s (rc=$rc)"
    [ "$rc" -eq 0 ] || FAILED_STAGES="$FAILED_STAGES map:build-tag-library"
    continue
  fi
  metric_stage=""
  case "$entry" in
    normalize:* | map:resolve-* | map:split-rebase) ;;
    *) metric_stage=1 ;;
  esac
  if [ -n "$metric_stage" ] && [ "${NIGHTLY_METRICS:-}" = "off" ]; then
    echo "run_sharded: stage '${stage}' took 0s (skipped, metrics gated by NIGHTLY_METRICS=off)"
    continue
  fi
  if [ -n "$metric_stage" ] && [ -n "$UPSTREAM_FAILED" ]; then
    echo "reprocess_recent_filers: skipped ${entry}, upstream failed:${UPSTREAM_FAILED}" >&2
    echo "run_sharded: stage '${stage}' took 0s (skipped, upstream failed)"
    continue
  fi
  program="scrooner-$kind"
  if ! run_sharded "$program" "$stage"; then
    FAILED_STAGES="$FAILED_STAGES $kind:$stage"
    if [ -z "$metric_stage" ] || [ "$entry" = "map:calculate" ]; then
      UPSTREAM_FAILED="$UPSTREAM_FAILED $entry"
    fi
  fi
done

# Queue depth after the run: what is still missing from core.filing and why. Reporting only, never fails the run.
QUEUE_STATE_FILE="$QUEUE_STATE" uv run python3 - <<'PY' || echo "reprocess_recent_filers: queue report failed" >&2
from scrooner_pipeline.normalizer.reprocess_queue import report_after_run
report_after_run()
PY
rm -f "$QUEUE_STATE"

if [ -n "$FAILED_STAGES" ]; then
  echo "reprocess_recent_filers: FAILED stages:$FAILED_STAGES" >&2
  exit 1
fi
echo "reprocess_recent_filers: done"
