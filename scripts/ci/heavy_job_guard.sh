#!/usr/bin/env bash
# Keep the FSN production write and the heavy nightly database jobs apart (2026-11-08).
#
# The write workflow used a fixed 18:00-21:30 UTC "nightly window", but GitHub starts the
# scheduled jobs hours late and at varying times (refresh scheduled 12:23 UTC; observed
# starts 17:47-21:49 UTC, ends up to 01:34 UTC, 2026-11-02..07), so a clock window cannot
# say whether a heavy job is running. This asks GitHub what is actually running.
#
#   heavy_job_guard.sh refuse-if-heavy
#       Exit 1 if any heavy-db-jobs workflow has a run in progress or waiting to start.
#       Used by pipeline-fsn-write.yml before it opens any connection.
#   heavy_job_guard.sh wait-for-write [max_minutes]
#       Wait while an FSN production write is in progress; exit 1 if it is still running
#       after max_minutes (default 330). Used as the first job of the scheduled heavy
#       workflows, so a late-starting nightly job never runs beside a write.
#
#   heavy_job_guard.sh require-green [sha]
#       Exit 0 only when the newest finished ci.yml result on main for sha (default: HEAD) or its nearest ancestor
#       is a success of the Python job. Fails CLOSED (red, not on main, no result, API error). Called by every
#       workflow that writes production data, before the write (audit 2026-12-25 row 19).
#
#   heavy_job_guard.sh wait-for-turn workflow [max_minutes] [workflow...]
#       Wait while any of these workflows has an EARLIER run (lower run id) active, queued ones included. Waits only ever
#       point from a later run to an earlier one, so runs that wait for each other's workflow cannot deadlock. The
#       orchestrator, resolver-data-refresh and resolver-rediff exclude each other this way, for the whole run.
#       HEAVY_GUARD_SUPERSEDE_EVENT=push: stop (superseded=true in GITHUB_OUTPUT) when a newer push-triggered run of the
#       first workflow exists.
#   heavy_job_guard.sh last-planned-run [event]
#       "<createdAt> <headSha>" of the newest successful orchestrator run that was not superseded.
#   heavy_job_guard.sh recalc-admit slots [max_minutes]
#       Admission of pipeline-recalc.yml: wait while any other database workflow is in progress (the nightly included), and
#       while the slots of EARLIER recalc runs (run-name "slots=N") plus these exceed RECALC_SLOTS (4 database jobs).
#       The reverse (the nightly waits for a recalc) is the gate below. Fails CLOSED; bounded.
#   heavy_job_guard.sh gate [max_minutes]
#       The one admission rule for the heavy database jobs that were killing each other (two Postgres restarts,
#       2026-12-25): the orchestrator's plan, the refresh, the data sanity run and the standard extract run one at a time.
#       A scoped recalculation (pipeline-recalc.yml) is gated the same way; recalc runs share the gate by slots (above).
#       Every one of them runs it in a step named "Heavy database gate"; HEAVY_GUARD_SELF names the caller.
#
#   heavy_job_guard.sh wait-until <deadline_epoch> idle <workflow> | run <run_id>
#       Wait for a workflow to have no unfinished run, or for one run to succeed, never past the deadline. Exit 0 = done,
#       1 = that run finished without success, 3 = the deadline passed and it is still unfinished (the caller defers: ends
#       green and hands the work to a later run). One deadline shared by several waits keeps their SUM inside the job timeout.
#
# Needs GH_TOKEN (the workflow's github.token with `actions: read`) and GITHUB_REPOSITORY.
set -euo pipefail

HEAVY_WORKFLOWS=(
  pipeline-refresh.yml
  pipeline-sanity.yml
  pipeline-tag-library.yml
  pipeline-recompute.yml
  pipeline-certify.yml
  pipeline-cells-load.yml
  pipeline-cells-proof.yml
  cells-load-stage.yml
  pipeline-fsn-load-filings.yml
  pipeline-fsn-load-bulk.yml
  onboard-company-identity.yml
  onboard-company-filings.yml
  pipeline-orchestrator.yml
  resolver-rediff.yml
  pipeline-recalc.yml
)
# FSN-write marker: wait-for-write waits on every workflow listed here. pipeline-fsn-load-filings.yml
# (the filing loader, fsn.* only) is one, so the top-100 flow and the nightly jobs wait for it. A workflow
# does not wait for itself: it sets HEAVY_GUARD_SELF to its own file name.
WRITE_WORKFLOWS=(pipeline-fsn-write.yml pipeline-fsn-load-filings.yml pipeline-fsn-load-bulk.yml onboard-company-filings.yml)
ACTIVE_STATUSES=(in_progress queued waiting pending requested)
POLL_SECONDS="${HEAVY_GUARD_POLL_SECONDS:-60}"

active_runs() {
  # Prints one line per active run of workflow $1: "<id> <status> <url>".
  # Exits non-zero if any gh call fails (set -e in a command substitution is not enough).
  local workflow=$1 status
  for status in "${ACTIVE_STATUSES[@]}"; do
    gh run list --repo "$GITHUB_REPOSITORY" --workflow "$workflow" --status "$status" \
      --limit 20 --json databaseId,status,url \
      --jq '.[] | "\(.databaseId) \(.status) \(.url)"' || return 1
  done
}

active_runs_status() {
  # one status of one workflow: "<id> <status> <url>" lines; non-zero on an API error
  gh run list --repo "$GITHUB_REPOSITORY" --workflow "$1" --status "$2" --limit 50 --json databaseId,status,url \
    --jq '.[] | "\(.databaseId) \(.status) \(.url)"'
}

refuse_if_heavy() {
  local workflow found=0 runs
  for workflow in "${HEAVY_WORKFLOWS[@]}"; do
    # a workflow does not refuse itself: its own run is the one in progress (HEAVY_GUARD_SELF, as in wait-for-write)
    [ "$workflow" = "${HEAVY_GUARD_SELF:-}" ] && continue
    if ! runs=$(active_runs "$workflow"); then
      echo "::error::could not list $workflow runs; refusing (a heavy job may be running)"
      exit 1
    fi
    if [ -n "$runs" ]; then
      found=1
      while read -r line; do
        echo "::error::$workflow is active: $line"
      done <<<"$runs"
    fi
  done
  if [ "$found" -eq 1 ]; then
    echo "::error::a heavy database job is running or queued; dispatch the write after it finishes"
    exit 1
  fi
  echo "no heavy database job is running or queued"
}

write_listing() {
  # Active runs of every FSN-write workflow except HEAVY_GUARD_SELF; non-zero if any gh call fails.
  local workflow out=""
  for workflow in "${WRITE_WORKFLOWS[@]}"; do
    [ "$workflow" = "${HEAVY_GUARD_SELF:-}" ] && continue
    # HEAVY_GUARD_IGNORE (space separated): write workflows this caller has been cleared to run beside (scrooner-79 decision
    # 2026-11-29: the top-100 stages may run beside the insert-only FSN bulk load, which writes fsn.* of companies past rank
    # 1,000). Every other FSN write is still waited for.
    case " ${HEAVY_GUARD_IGNORE:-} " in *" $workflow "*) continue;; esac
    out+="$(active_runs "$workflow")"$'\n' || return 1
  done
  printf '%s' "$out"
}

wait_for_write() {
  # Fails CLOSED: a GitHub API error is "unknown", never "no write" (it waits and asks again).
  # Bounded: after max_minutes of wall-clock time it exits 1, so a hung write fails the
  # nightly job instead of blocking it forever (the write's own jobs time out at 340 min).
  local max_minutes=${1:-330} start=$SECONDS listing runs waited state
  while :; do
    waited=$((SECONDS - start))
    if listing=$(write_listing); then
      runs=$(grep -E ' in_progress ' <<<"$listing" || true)
      if [ -z "$runs" ]; then
        echo "no FSN production write in progress"
        return 0
      fi
      state="in progress: $runs"
    else
      state="unknown (the GitHub API call failed)"
      echo "::warning::could not list the FSN write workflow runs; treating a write as possibly in progress"
    fi
    if [ "$waited" -ge $((max_minutes * 60)) ]; then
      echo "::error::after ${max_minutes} minutes an FSN production write is still $state"
      exit 1
    fi
    echo "waiting for the FSN production write (${waited}s so far); write $state"
    sleep "$POLL_SECONDS"
  done
}

wait_for_idle() {
  # wait-for-idle max_minutes workflow...: wait while any listed workflow (other than HEAVY_GUARD_SELF) has a run IN PROGRESS.
  # Only in_progress counts (a queued run waits behind us, so two waiting guards can never block each other). Fails CLOSED on an
  # API error, bounded like wait_for_write. The orchestrator uses it so it never runs beside top100-flow or the refresh.
  # HEAVY_GUARD_DEFER=true: when the time is spent and a run really is in progress, write deferred=true to GITHUB_OUTPUT and
  # exit 0 (the caller skips its work). An unreadable run list still fails.
  local max_minutes=$1 start=$SECONDS workflow runs out waited; shift
  while :; do
    waited=$((SECONDS - start)); out=""; local ok=1
    for workflow in "$@"; do
      [ "$workflow" = "${HEAVY_GUARD_SELF:-}" ] && continue
      if ! runs=$(gh run list --repo "$GITHUB_REPOSITORY" --workflow "$workflow" --status in_progress --limit 20 \
            --json databaseId,status,url --jq '.[] | "\(.databaseId) \(.status) \(.url)"'); then ok=0; break; fi
      out+="$runs"
    done
    if [ "$ok" -eq 1 ] && [ -z "$out" ]; then echo "none of $* is in progress"; return 0; fi
    [ "$ok" -eq 1 ] || echo "::warning::could not list runs; treating a heavy run as possibly in progress"
    if [ "$waited" -ge $((max_minutes * 60)) ]; then
      if [ "$ok" -eq 1 ] && [ "${HEAVY_GUARD_DEFER:-}" = true ]; then
        echo "::warning::deferred: after ${max_minutes} minutes a heavy run is still in progress; nothing done: $out"
        echo "deferred=true" >>"${GITHUB_OUTPUT:-/dev/null}"
        return 0
      fi
      echo "::error::after ${max_minutes} minutes a heavy run is still in progress or unknown: $out"; exit 1
    fi
    echo "waiting for idle (${waited}s so far): $out"
    sleep "$POLL_SECONDS"
  done
}

wait_until() {
  local deadline=$1 kind=$2 target=$3 st out state
  while :; do
    if [ "$kind" = run ]; then
      state=$(gh run view "$target" --repo "$GITHUB_REPOSITORY" --json status,conclusion --jq '.status + "/" + .conclusion') \
        || state="unknown/"
      case "$state" in
        completed/success) return 0;;
        completed/*) echo "::error::run $target ended $state"; return 1;;
      esac
    else
      state=idle
      for st in "${ACTIVE_STATUSES[@]}"; do
        if ! out=$(active_runs_status "$target" "$st"); then state="unknown"; break; fi
        [ -z "$out" ] || { state="busy"; break; }
      done
      [ "$state" != idle ] || return 0
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then echo "wait budget spent: $kind $target is $state"; return 3; fi
    echo "waiting for $kind $target ($state)"
    sleep "$POLL_SECONDS"
  done
}

newer_run_of_event() {
  # ids of active runs of workflow $1 started by event $2 that are newer than this run
  local st
  for st in "${ACTIVE_STATUSES[@]}"; do
    gh run list --repo "$GITHUB_REPOSITORY" --workflow "$1" --event "$2" --status "$st" --limit 50 --json databaseId \
      --jq '.[].databaseId' || return 1
  done | awk -v me="$GITHUB_RUN_ID" 'NF && $1 + 0 > me + 0' | sort -u | tr '\n' ' '
}

wait_for_turn() {
  # wait-for-turn workflow [max_minutes] [workflow...]: FIFO queue for workflows that must not run beside each other. GitHub's
  # `concurrency:` keeps ONE pending run and CANCELS the older pending one when another is dispatched (2026-11-29: that
  # cancelled a queued 75-company re-prove). Without a group every dispatch is kept; this waits until no run of any listed
  # workflow with a LOWER run id (an earlier dispatch) is in progress, queued, pending or waiting. Fails CLOSED on an API
  # error; bounded.
  local wf=$1 max_minutes=${2:-330} start=$SECONDS runs ids earlier waited newer w st
  if [ $# -ge 2 ]; then shift 2; else shift; fi
  local others=("$@")
  : "${GITHUB_RUN_ID:?GITHUB_RUN_ID is required}"
  while :; do
    waited=$((SECONDS - start))
    # an unreadable list supersedes nothing: the run keeps its place
    if [ -n "${HEAVY_GUARD_SUPERSEDE_EVENT:-}" ] && newer=$(newer_run_of_event "$wf" "$HEAVY_GUARD_SUPERSEDE_EVENT") \
        && [ -n "${newer// /}" ]; then
      echo "superseded: newer $HEAVY_GUARD_SUPERSEDE_EVENT run(s) of $wf are waiting and cover this one: $newer"
      echo "superseded=true" >>"${GITHUB_OUTPUT:-/dev/null}"
      return 0
    fi
    if runs=$(for w in "$wf" ${others[@]+"${others[@]}"}; do
                for st in "${ACTIVE_STATUSES[@]}"; do active_runs_status "$w" "$st" || exit 1; done
              done); then
      earlier=$(awk -v me="$GITHUB_RUN_ID" 'NF && $1 + 0 < me + 0 {print $1}' <<<"$runs" | sort -u | tr '\n' ' ')
      if [ -z "${earlier// /}" ]; then echo "my turn: no earlier run of $wf ${others[*]+${others[*]}} is active"; return 0; fi
      echo "waiting for earlier runs of $wf ${others[*]+${others[*]}} (${waited}s so far): $earlier"
    else
      echo "::warning::could not list runs; treating an earlier run as possibly active"
    fi
    if [ "$waited" -ge $((max_minutes * 60)) ]; then echo "::error::after ${max_minutes} minutes an earlier run of $wf ${others[*]+${others[*]}} is still active or unknown"; exit 1; fi
    sleep "$POLL_SECONDS"
  done
}

last_planned_run() {
  # "<createdAt> <headSha>" of the newest successful orchestrator run [of event $1] that did its work. A superseded push run
  # ends green without planning, so its head must never become a diff base (it uploads the artifact orchestrator-superseded).
  local event=${1:-} skipped runs
  skipped=$(gh api "repos/$GITHUB_REPOSITORY/actions/artifacts?name=orchestrator-superseded&per_page=100" \
    --jq '.artifacts[].workflow_run.id') || return 1
  runs=$(gh run list --repo "$GITHUB_REPOSITORY" --workflow pipeline-orchestrator.yml --status success \
    ${event:+--event "$event"} --limit 100 --json databaseId,createdAt,headSha \
    --jq '.[] | "\(.databaseId) \(.createdAt) \(.headSha)"') || return 1
  awk -v skip="$(tr '\n' ' ' <<<"$skipped")" 'BEGIN { n = split(skip, a, " "); for (i = 1; i <= n; i++) s[a[i]] = 1 }
    NF && !($1 in s) { print $2, $3; exit }' <<<"$runs"
}

GATED_WORKFLOWS=(pipeline-orchestrator.yml pipeline-refresh.yml pipeline-sanity.yml pipeline-standard-extract.yml pipeline-recalc.yml)
GATE_STEP="Heavy database gate"
# the orchestrator holds the gate only until this job of it has ended (its shards are admission-controlled on connections)
ORCHESTRATOR_PLAN_JOB="Events, planner, daily sweep"

gate_state() {
  # run $2 of workflow $1: "holds" (passed the gate and still doing the heavy part), "waiting" (at the gate) or nothing
  gh run view "$2" --repo "$GITHUB_REPOSITORY" --json jobs --jq "
    ([.jobs[].steps[]? | select(.name == \"$GATE_STEP\")] | first) as \$g
    | ([.jobs[] | select(.name == \"$ORCHESTRATOR_PLAN_JOB\" and .status == \"completed\")] | length) as \$planned
    | if \$g == null then \"\"
      elif \$g.status == \"in_progress\" then \"waiting\"
      elif \$g.conclusion == \"success\" and (\"$1\" != \"pipeline-orchestrator.yml\" or \$planned == 0) then \"holds\"
      else \"\" end"
}

gate() {
  # A run waits for every run that holds the gate, and for an EARLIER run (lower id) still waiting at it. A run that has
  # not reached its gate step yet (queued, or in an earlier wait) blocks nobody, so this cannot deadlock with the other
  # waits. Fails CLOSED on an API error; bounded. Two runs reaching the gate within the API's step-status delay can both
  # pass.
  local max_minutes=${1:-330} start=$SECONDS workflow ids id state blockers ok waited
  : "${GITHUB_RUN_ID:?GITHUB_RUN_ID is required}"
  while :; do
    waited=$((SECONDS - start)); blockers=""; ok=1
    for workflow in "${GATED_WORKFLOWS[@]}"; do
      [ "$workflow" = "${HEAVY_GUARD_SELF:-}" ] && continue
      ids=$(gh run list --repo "$GITHUB_REPOSITORY" --workflow "$workflow" --status in_progress --limit 20 \
            --json databaseId --jq '.[].databaseId') || { ok=0; break; }
      for id in $ids; do
        state=$(gate_state "$workflow" "$id") || { ok=0; break 2; }
        if [ "$state" = holds ] || { [ "$state" = waiting ] && [ "$id" -lt "$GITHUB_RUN_ID" ]; }; then
          blockers+=" $workflow:$id($state)"
        fi
      done
    done
    if [ "$ok" -eq 1 ] && [ -z "$blockers" ]; then echo "heavy database gate: open"; return 0; fi
    [ "$ok" -eq 1 ] || echo "::warning::could not read the other runs; treating the gate as closed"
    if [ "$waited" -ge $((max_minutes * 60)) ]; then
      echo "::error::after ${max_minutes} minutes the heavy database gate is still closed or unknown:$blockers"; exit 1
    fi
    echo "waiting at the heavy database gate (${waited}s so far):$blockers"
    sleep "$POLL_SECONDS"
  done
}

RECALC_WORKFLOW=pipeline-recalc.yml
RECALC_SLOTS=4
# database jobs outside HEAVY_WORKFLOWS and WRITE_WORKFLOWS that a recalc must not run beside either
RECALC_ALSO_WAITS_FOR=(pipeline-orchestrator-reprove.yml top100-flow.yml pipeline-standard-extract.yml pipeline-tag-library-rebuild.yml)

recalc_admit() {
  local mine=$1 max_minutes=${2:-330} start=$SECONDS workflow status runs busy used ok waited id slots
  : "${GITHUB_RUN_ID:?GITHUB_RUN_ID is required}"
  case "$mine" in [1-4]) ;; *) echo "::error::slots must be 1-$RECALC_SLOTS"; exit 1;; esac
  while :; do
    waited=$((SECONDS - start)); busy=""; used=0; ok=1
    for workflow in "${HEAVY_WORKFLOWS[@]}" "${WRITE_WORKFLOWS[@]}" "${RECALC_ALSO_WAITS_FOR[@]}"; do
      [ "$workflow" = "$RECALC_WORKFLOW" ] && continue
      runs=$(active_runs_status "$workflow" in_progress) || { ok=0; break; }
      [ -z "$runs" ] || busy+=" $workflow"
    done
    if [ "$ok" -eq 1 ]; then
      runs=$(for status in "${ACTIVE_STATUSES[@]}"; do
               gh run list --repo "$GITHUB_REPOSITORY" --workflow "$RECALC_WORKFLOW" --status "$status" --limit 50 \
                 --json databaseId,displayTitle --jq '.[] | "\(.databaseId) \(.displayTitle)"' || exit 1
             done) || ok=0
    fi
    if [ "$ok" -eq 1 ]; then
      while read -r id slots; do
        [ -n "$id" ] && [ "$id" -lt "$GITHUB_RUN_ID" ] || continue
        # an unreadable title counts as the whole budget
        slots=$(grep -oE 'slots=[1-4]( |$)' <<<"$slots" | head -1 | tr -dc '1-4' || true)
        used=$((used + ${slots:-$RECALC_SLOTS}))
      done <<<"$(sort -u <<<"$runs")"
      if [ -z "$busy" ] && [ $((used + mine)) -le "$RECALC_SLOTS" ]; then
        echo "recalc admitted: $mine slot(s), $used held by earlier recalc runs"; return 0
      fi
    else
      echo "::warning::could not list runs; treating the database as busy"
    fi
    if [ "$waited" -ge $((max_minutes * 60)) ]; then
      echo "::error::after ${max_minutes} minutes not admitted: busy:$busy, slots held $used, wanted $mine"; exit 1
    fi
    echo "waiting for admission (${waited}s so far): busy:${busy:- none}, slots held $used, wanted $mine"
    sleep "$POLL_SECONDS"
  done
}

# the `name:` of the Python job in ci.yml (test_ci_require_green.py keeps them equal)
CI_PYTHON_JOB="Python tests and correctness lint"

deny() {
  echo "::error::require-green: $*; no production write"
  exit 1
}

require_green() {
  local sha=${1:-} where runs history candidate id result conclusion
  [ -n "$sha" ] || sha=$(git rev-parse HEAD) || deny "no sha"
  : "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
  # only code that is on main: a branch commit would otherwise borrow a main ancestor's green result
  where=$(gh api "repos/$GITHUB_REPOSITORY/compare/main...$sha" --jq .status) || deny "GitHub API error comparing $sha with main"
  case "$where" in identical|behind) ;; *) deny "$sha is not on main ($where)";; esac
  runs=$(gh run list --repo "$GITHUB_REPOSITORY" --workflow ci.yml --branch main --event push --status completed \
          --limit 100 --json databaseId,headSha,conclusion --jq '.[] | "\(.headSha) \(.databaseId) \(.conclusion)"') \
    || deny "GitHub API error listing ci.yml runs"
  history=$(gh api "repos/$GITHUB_REPOSITORY/commits?sha=$sha&per_page=100" --jq '.[].sha') \
    || deny "GitHub API error listing the history of $sha"
  # newest commit first; a commit with no run (bot pushes start none) or a Python job that never ran (skipped, or cancelled
  # while pending) says nothing. One that STARTED and was cancelled (the job timeout reports as cancelled) is not green.
  for candidate in $history; do
    while read -r id result; do
      [ -n "$id" ] || continue
      [ "$result" != startup_failure ] || deny "ci.yml run $id for $candidate did not start"
      conclusion=$(gh run view "$id" --repo "$GITHUB_REPOSITORY" --json jobs \
        --jq ".jobs[] | select(.name == \"$CI_PYTHON_JOB\")
              | if .conclusion == \"cancelled\" and any(.steps[]?; .conclusion == \"success\") then \"cut_short\" else .conclusion end") \
        || deny "GitHub API error reading ci.yml run $id"
      case "$conclusion" in
        success) echo "require-green: ci.yml Python job succeeded on $candidate (run $id), covering $sha"; return 0;;
        ""|skipped|cancelled) ;;
        *) deny "ci.yml Python job is '$conclusion' on $candidate (run $id), the newest result covering $sha";;
      esac
    done <<<"$(awk -v s="$candidate" '$1 == s {print $2, $3}' <<<"$runs")"
  done
  deny "no finished ci.yml Python result for $sha or its last 100 ancestors"
}

case "${1:-}" in
  require-green) shift; require_green "$@" ;;
  wait-for-turn) shift; wait_for_turn "$@" ;;
  wait-for-idle) shift; wait_for_idle "$@" ;;
  last-planned-run) shift; last_planned_run "$@" ;;
  gate) shift; gate "$@" ;;
  recalc-admit) shift; recalc_admit "$@" ;;
  wait-until) shift; wait_until "$@" ;;
  refuse-if-heavy) refuse_if_heavy ;;
  wait-for-write) shift; wait_for_write "$@" ;;
  *) echo "usage: $0 refuse-if-heavy | wait-for-write [max_minutes] | wait-for-idle max_minutes workflow... | wait-for-turn workflow [max_minutes] [workflow...] | last-planned-run [event] | require-green [sha] | gate [max_minutes] | wait-until deadline_epoch idle|run target | recalc-admit slots [max_minutes]" >&2; exit 2 ;;
esac
