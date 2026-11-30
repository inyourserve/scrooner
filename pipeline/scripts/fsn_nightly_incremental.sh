#!/usr/bin/env bash
# Nightly hybrid incremental (data-team/strategy/team/FSN-NIGHTLY-INCREMENTAL-DESIGN-2026-11-09.md).
#
# Runs inside pipeline-refresh.yml after `scrooner-incremental` (core.filing is fresh) and before
# reprocess_recent_filers.sh (the old normalizer and mapper). FSN_NIGHTLY_STAGE:
#   off   (default) nothing
#   build fetch + convert the day's new 10-K/10-Q filings of the cohort; local files only
#   load  + `scrooner-fsn load --increment` and `pilot` (map, checks, select): writes fsn.* only
#   write + the tag-map write (`scrooner-map tagmap-plan --apply`, rule company_tag_map.select@1) for the
#         night's companies that have a company_tag_map; values come from the SEC company facts
# load and write are production writes (the founder switched write on 2026-11-29).
# Wall clock (2026-11-30, after run 46308059205 timed out inside `pilot` and never reached the write): the whole
# script has FSN_NIGHTLY_WALL_MIN minutes (default 45; the workflow step timeout is 5 more). Phases run in the order
# build, load, WRITE, pilot; each gets min(its measured size, what is left). The write comes before `pilot`
# (learning rows only, ~63 s per company measured) so a slow pilot can never starve it; the pilot only gets the
# companies that fit and the rest go to the orchestrator. Whatever is left over (deferred, failed or unloaded
# filings, companies the pilot skipped) is handed to the orchestrator (`scrooner-fsn handoff`: ops.pipeline_event).
# A deferred filing is a clean handover (exit 0, ::warning). A timeout or a failed phase is NOT silent: ::error and
# exit 1, after the handoff has run. The old path stays the writer of a company until its FSN write has committed
# (fsn_store/new_path.py: membership = the protected rows written in the write's own transaction).
set -uo pipefail

STAGE="${FSN_NIGHTLY_STAGE:-off}"
OUT="${FSN_NIGHTLY_OUT:-out-fsn-nightly}"
MAX_BACKENDS="${MAX_BACKENDS:-60}"
FSN="uv run --project pipeline scrooner-fsn"

case "$STAGE" in
  off) echo "fsn nightly: FSN_NIGHTLY_STAGE=off, skipped"; exit 0 ;;
  build|load|write) ;;
  *) echo "::warning::fsn nightly: unknown FSN_NIGHTLY_STAGE '$STAGE', skipped"; exit 0 ;;
esac

warn() { echo "::warning::fsn nightly: $*"; }
FAILED=""
fail() { echo "::error::fsn nightly: $*"; FAILED="$FAILED $*;"; }
mkdir -p "$OUT"
WALL_MIN="${FSN_NIGHTLY_WALL_MIN:-45}"
START=$(date +%s)
# minutes left of the wall cap, never below 1
left_min() { local l=$(( WALL_MIN - ( $(date +%s) - START ) / 60 )); [ "$l" -lt 1 ] && l=1; echo "$l"; }
cap() { local l; l=$(left_min); [ "$1" -lt "$l" ] && echo "$1" || echo "$l"; }
# measured per company (run 46308059205): load 2.0 s, pilot 63 s
LOAD_SEC_PER_CO="${FSN_LOAD_SEC_PER_CO:-6}"
PILOT_SEC_PER_CO="${FSN_PILOT_SEC_PER_CO:-70}"
handoff() {
  uv run --project pipeline scrooner-fsn handoff --report "$OUT/nightly.json" ${1:+--pilot-left "$1"} \
    || fail "handoff failed: leftovers were NOT recorded"
}

# the window reaches back to the day after the latest SEC FSN set in the store (the backfill), or
# FSN_NIGHTLY_SINCE; FSN_NIGHTLY_MAX_MINUTES caps fetching and defers the rest to the next night
MAX_MIN="${FSN_NIGHTLY_MAX_MINUTES:-25}"
[ "$MAX_MIN" -gt $((WALL_MIN - 15)) ] && [ "$STAGE" != build ] && MAX_MIN=$((WALL_MIN - 15))
SINCE_ARGS=()
[ -n "${FSN_NIGHTLY_SINCE:-}" ] && SINCE_ARGS=(--since "$FSN_NIGHTLY_SINCE")
# ${arr[@]+"${arr[@]}"}: bash before 4.4 (macOS /bin/bash 3.2) treats an empty array as unset under
# set -u and aborts with "SINCE_ARGS[@]: unbound variable"; this form expands to nothing instead.
if ! timeout $((MAX_MIN + 5))m $FSN nightly --out "$OUT/companies" --report "$OUT/nightly.json" --max-minutes "$MAX_MIN" ${SINCE_ARGS[@]+"${SINCE_ARGS[@]}"}; then
  fail "build failed or timed out (see the step log); the orchestrator's new_filing producer re-finds every filing fsn.filing lacks; the old mapper runs as before"
  exit 1
fi
CIKS="$(cat "$OUT/companies/ciks.txt" 2>/dev/null || true)"
if [ -z "$CIKS" ]; then
  echo "fsn nightly: no new filing built"
  [ "$STAGE" != build ] && [ -f "$OUT/nightly.json" ] && handoff   # deferred/failed filings still go to the orchestrator
  [ -n "$FAILED" ] && exit 1
  exit 0
fi
[ "$STAGE" = build ] && exit 0

used=$(psql "$DATABASE_URL" -tAc "select count(*) from pg_stat_activity where backend_type = 'client backend'" 2>/dev/null || echo 999)
if [ "$used" -gt $((MAX_BACKENDS - 2)) ]; then
  warn "$used client backends, no headroom under $MAX_BACKENDS; load skipped, the filings are handed to the orchestrator"
  handoff
  [ -n "$FAILED" ] && exit 1
  exit 0
fi

LOAD_MIN=$(( ( $(echo "$CIKS" | tr ',' '\n' | grep -c .) * LOAD_SEC_PER_CO ) / 60 + 3 ))
if ! timeout "$(cap "$LOAD_MIN")m" $FSN load --companies "$OUT/companies" --increment --report "$OUT/load.json"; then
  fail "increment load failed or timed out"
  handoff
  exit 1
fi
IDS=$(python3 - "$OUT/nightly.json" <<'PY'
import json, sys
print(",".join(sorted({str(f["company_id"]) for f in json.load(open(sys.argv[1]))["filings"]})))
PY
)
# write: the tag-map write path (rule company_tag_map.select@1 over the SEC company facts) for the night's companies
# that have analytics.company_tag_map rows; one transaction per company with its protected rows and ownership.
# Companies without a tag map are not written (they stay on the old path until their map exists).
if [ "$STAGE" = write ] && [ -n "$IDS" ]; then
  MAPPED=$(psql "$DATABASE_URL" -tAc "set statement_timeout = '15s'; select string_agg(distinct company_id::text, ',') from analytics.company_tag_map where company_id = any('{${IDS}}'::bigint[])" 2>/dev/null | tail -1)
  if [ -z "$MAPPED" ]; then
    echo "fsn nightly: none of tonight's companies has a tag map; nothing written"
  else
    SCROONER_RULES_ENABLED="${SCROONER_RULES_ENABLED:+$SCROONER_RULES_ENABLED,}company_tag_map.select@1" \
      timeout "$(cap 30)m" uv run --project pipeline scrooner-map tagmap-plan --company-ids "$MAPPED" --apply \
      --before-image-dir "$OUT/before_image" > "$OUT/tagmap-plan.txt" 2>&1
    rc=$?
    cat "$OUT/tagmap-plan.txt"
    if [ "$rc" -eq 124 ]; then fail "tag-map write TIMED OUT (each company is its own transaction; companies not reached stay on the old path)"
    elif [ "$rc" -ne 0 ]; then fail "tag-map write failed or reported NEITHER cells (see $OUT/tagmap-plan.txt)"; fi
  fi
fi

# pilot (learning rows in fsn.* only): last, and only the companies that fit the time left
ALL="$CIKS"
FIT=$(( ( $(left_min) * 60 - 120 ) / PILOT_SEC_PER_CO ))
[ "$FIT" -lt 0 ] && FIT=0
PILOT_NOW=$(echo "$ALL" | tr ',' '\n' | grep . | head -n "$FIT" | paste -sd, -)
PILOT_LEFT=$(echo "$ALL" | tr ',' '\n' | grep . | tail -n +$((FIT + 1)) | paste -sd, -)
if [ -n "$PILOT_NOW" ]; then
  timeout "$(cap 60)m" $FSN pilot --ciks "$PILOT_NOW" --out "$OUT/pilot"
  rc=$?
  if [ "$rc" -eq 124 ]; then
    fail "pilot TIMED OUT; its companies are handed to the orchestrator"
    PILOT_LEFT="$ALL"
  elif [ "$rc" -ne 0 ]; then
    warn "map/checks/select failed for some companies (see $OUT/pilot/failed.json)"
  fi
fi
printf '%s' "$PILOT_LEFT" > "$OUT/pilot-left.txt"
[ -n "$PILOT_LEFT" ] && warn "pilot reached $FIT of the night's companies; the rest go to the orchestrator"
handoff "$OUT/pilot-left.txt"
if [ -n "$FAILED" ]; then exit 1; fi
exit 0
