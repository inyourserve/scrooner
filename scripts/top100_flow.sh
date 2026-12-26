#!/bin/zsh
# Top-110 per-company flow (founder approvals 2026-11-13/14: load, guarded new-system-only rewrite, proof --write,
# era guard). Runs one company (or a short id list) through the chain on a fresh worktree of origin/main, then appends
# its coverage line to .runs/top100_flow/flow_results.tsv. All run state lives under the repo's gitignored .runs/,
# never /tmp, so a restart costs only a relaunch. Usage: scripts/top100_flow.sh <company_id[,id...]> <tag>
# Parallel: xargs -P 8 -I{} scripts/top100_flow.sh {} c{} < ids.txt
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin:$PATH
set -u; setopt pipefail
command -v zstd >/dev/null || { echo "zstd missing"; exit 90; }
# CI mode (GitHub Actions, TOP100_CI=1): the checkout of origin/main is the worktree, the venv is pipeline/.venv from
# `uv sync`, secrets come from the job env, and the Mac-only pieces (disk floor, worktree add/remove, .env) are skipped.
# The chain below is identical in both modes.
CI_MODE=${TOP100_CI:-}
IDS=${1:?ids}; TAG=${2:?tag}
REPO=$(cd "$(dirname "$0")/.." && pwd); S=$REPO/.runs/top100_flow; mkdir -p $S
W=$S/wt-$TAG; O=$S/run_$TAG; rm -rf $O; mkdir -p $O
cd $REPO
# Never leave a company blank (2026-12-25, run 51832376152: the export refused after the rewrite; 28 companies had display
# rows pointing at deleted canonical_fact rows and 0 rows in analytics.shown_cell, which fails closed on a gone fact). The
# chain's steps are separate processes and cannot share a transaction, so: (1) whatever the export can refuse is checked
# before the first write (--preflight), and (2) $DIRTY exists from before a canonical_fact write until an export with
# --write-display-state has succeeded; any exit that finds it rebuilds the display state, and if that fails too, queues a
# proof_only re-run of the company with the orchestrator. The orchestrator reads the same marker after a killed flow.
DIRTY=$O/facts_dirty
rebuild_display() {
  [ -f $DIRTY ] || return 0
  echo "canonical_fact was written and the display state not yet rebuilt: rebuilding for $IDS"
  mkdir -p $O/coverage_recovery
  local t
  for t in 1 2; do
    PYTHONPATH=pipeline/src $PY pipeline/scripts/top100_coverage.py $O/coverage_recovery --write-display-state --company-ids $IDS ${RANK_SRC[@]} > $O/coverage_recovery.txt 2>&1 && { rm -f $DIRTY; echo "display state rebuilt for $IDS"; return 0; }
  done
  tail -3 $O/coverage_recovery.txt
  if PYTHONPATH=pipeline/src $PY -m scrooner_pipeline.orchestrator.display_rebuild --company-ids $IDS > $O/display_rebuild.txt 2>&1; then echo "DISPLAY_REBUILD_QUEUED $IDS"
  else tail -3 $O/display_rebuild.txt; echo "DISPLAY_REBUILD_NOT_QUEUED $IDS: company may be blank until it is re-run"; fi
}
on_exit() {
  rebuild_display
  # Mac mode: every exit, clean or failed, removes this run's own worktree (and only it)
  [ -z "$CI_MODE" ] && { cd $REPO && git worktree remove --force $W 2>/dev/null; git worktree prune 2>/dev/null; }
}
# a signal becomes an exit, so the EXIT trap also runs on a cancel or a stage timeout (TERM first, then KILL)
trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM
trap on_exit EXIT
[ -z "$CI_MODE" ] && {
# disk floor (Dhairya 2026-11-14): a full disk hangs a process silently, so a run waits while free space on the
# volume is under FREE_FLOOR_GB (default 8) and never starts a worktree below it
FLOOR=${FREE_FLOOR_GB:-8}
while [ "$(df -g $S | awk 'NR==2{print $4}')" -lt "$FLOOR" ]; do echo "$(date -u +%H:%MZ) $TAG waiting: free < ${FLOOR}GB" >> $S/disk_wait.log; sleep 120; done
# a run never touches another run's tree (on_exit removes this one)
# parallel workers fetch at once; a ref-lock collision is retried, never fatal
for t in 1 2 3 4 5 6; do git fetch -q 2>/dev/null && break; sleep $((RANDOM % 7 + 2)); done
for t in 1 2 3; do rm -rf $W; git worktree prune 2>/dev/null; git worktree add -q --detach $W origin/main 2>/dev/null && break; sleep $((RANDOM % 5 + 2)); done
[ -d $W/pipeline ] || exit 2
ln -s $REPO/pipeline/.venv $W/pipeline/.venv; cd $W
set -a; source $REPO/pipeline/.env; set +a
}
[ -n "$CI_MODE" ] && { W=$REPO; cd $W; }
# optional rank source for the coverage export (any CSV with rank, ticker, company_id): an ARRAY, because zsh does not word-split an
# unquoted ${VAR:+--flag $VAR} (the flag and its value arrived as one argument)
RANK_SRC=(); [ -n "${TOP100_RANK_SOURCE:-}" ] && RANK_SRC=(--rank-source "$TOP100_RANK_SOURCE")
export SCROONER_RULES_ENABLED=company_tag_map.select@1 PYTHONPATH=pipeline/src
PY=$W/pipeline/.venv/bin/python
echo "code: $(git rev-parse --short HEAD)"
q() { $PY -c "
import os,psycopg,sys
with psycopg.connect(os.environ.get('SCROONER_DATABASE_URL') or os.environ['DATABASE_URL']) as c:
    c.execute(\"set statement_timeout='5min'\")
    print(c.execute(sys.argv[1]).fetchone()[0])" "$1"; }
while [ "$(q 'select count(*) from pg_stat_activity')" -gt 80 ]; do sleep 60; done
CIKS=$(q "select string_agg(cik, ',') from core.company where id in ($IDS)") || { echo "company lookup failed"; exit 14; }
TK=$(q "select string_agg(primary_ticker, '|') from core.company where id in ($IDS)") || { echo "company lookup failed"; exit 14; }
[ -n "$CIKS" ] && [ "$CIKS" != None ] || { echo "no core.company row for ids $IDS"; exit 14; }
# Every file input the coverage export can refuse (rank-set membership, lookup, fix pages, verdicts, templates), checked
# with no database and BEFORE the first write of this run.
mkdir -p $O/coverage; PYTHONPATH=pipeline/src $PY pipeline/scripts/top100_coverage.py $O/coverage --preflight --company-ids $IDS ${RANK_SRC[@]} > $O/preflight.txt 2>&1 || { echo "coverage preflight refused: nothing written"; tail -3 $O/preflight.txt; exit 17; }
# companies with no 10-K of their own before the template window: data-driven (was a hard-coded CIK list, 2026-11-16);
# the rule and its cutoff are in pipeline/src/scrooner_pipeline/onboarding/no_filing.py. A failed check stops the run.
NOFILE=$($PY -m scrooner_pipeline.onboarding.no_filing --company-ids "$IDS" --explain 2> $O/no_filing_why.txt) || { tail -3 $O/no_filing_why.txt; exit 13; }
echo "no-filing ciks: ${NOFILE:-none}"
R=$O/reads; mkdir -p $R/fixes
for f in data-team/companies/reads/*-docmap-*; do t=${${f:t}%%-docmap-*}; echo $t | grep -Eqx "$TK" && cp $f $R/; done
for f in data-team/companies/reads/fixes/*-fixes-*.csv(N); do t=${${f:t}%%-fixes-*}; echo $t | grep -Eqx "$TK" && cp $f $R/fixes/; done
echo "docmaps $(ls $R/*.csv 2>/dev/null | wc -l) fix files $(ls $R/fixes | wc -l)"
PG="-c statement_timeout=900000"
PGOPTIONS=$PG $PY -m scrooner_pipeline.jobs.map docmap-load $R --conflicts-out $O/conflicts.csv --rejects-out $O/rejects.csv --extend-eras --era-log $O/era_log.csv --predictor-eras data-team/tags/exam/eras --no-filing-ciks "$NOFILE" --apply > $O/1.txt 2>&1 || { tail -3 $O/1.txt; exit 11; }
head -1 $O/1.txt | cut -c1-220
RES=$(PYTHONPATH=pipeline/src $PY -c "from scrooner_pipeline.mapper import resolver_files as rf; print(rf.resolver_source() or '')") || { echo "resolver source lookup failed"; exit 15; }  # per-company dir, else the single file
if [ -n "$RES" ]; then
  PGOPTIONS=$PG $PY -m scrooner_pipeline.jobs.map structural-load $RES --company-ids $IDS --conflicts-out $O/s_conflicts.csv --exceptions-out $O/s_exceptions.csv --rejects-out $O/s_rejects.csv --apply > $O/1s.txt 2>&1 || { tail -3 $O/1s.txt; exit 12; }
  grep -iE "structural-load|written|exceptions" $O/1s.txt | head -2 | cut -c1-220
fi
# tagmap-plan rolls back ONE company's transaction on an exception, prints "  <cid>: ERROR <class>: <msg>" and still exits 0
# (one company never hides the others). That line was only echoed, so a company whose plan failed every run reported
# "done" while canonical_fact was never written (2026-11-30..12-06: all 112 display-state companies). plan_errors lists
# those lines; plan() records the companies in PLAN_ERR (reset each pass: the last pass decides). When every company of
# the run errored the chain stops at once (exit 22); otherwise the others finish and the flow exits 22 at the end with
# the error lines last, so the orchestrator's stage 3 fails that company (Transient on a timeout, else a dead letter).
plan_errors() { grep -hE '^ *[0-9]+: ERROR' "$1" | sed -E 's/^ +//' | cut -c1-600; }
typeset -A PLAN_ERR
plan() { mkdir -p $O/bi_$1; PGOPTIONS=$PG $PY -m scrooner_pipeline.jobs.map tagmap-plan --company-ids $IDS --statement-timeout 900s --apply --coverage-gate --coverage-gate-scope concept --docmap-reads $R --before-image-dir $O/bi_$1 > $O/plan_$1.txt 2> $O/plan_$1.err || { tail -3 $O/plan_$1.err; exit 21; }
  PLAN_ERR=(); local errs; errs=$(plan_errors $O/plan_$1.txt)
  [ -z "$errs" ] && return 0
  print -r -- "$errs" | sed "s/^/tagmap-plan $1 /" | tee -a $O/plan_errors.txt
  for c in ${(f)"$(print -r -- "$errs" | cut -d: -f1)"}; do PLAN_ERR[$c]=TAGMAP_ERROR; done
  [ ${#PLAN_ERR} -lt ${#${(s:,:)IDS}} ] || { echo "TAGMAP_ERROR: tagmap-plan wrote nothing for any company of $IDS"; print -r -- "$errs" | sed 's/^/TAGMAP_ERROR /'; exit 22; }; }
# proof --write is rule-scoped by default (ONE-PATH step 1, proof/rules.py): it writes only cells with no current row or
# whose recorded rules changed, and stamps untouched legacy rows with their rule record. `--full` rewrites every cell.
# So after a rule bump the cells the export would report as proof_stale are re-proved here, before the export below.
proof() { for c in ${(s:,:)CIKS}; do PGOPTIONS=$PG $PY -c "import sys; from scrooner_pipeline.jobs.proof import app; sys.argv=['p','run','--ciks','$c','--report','$O/proof_$1_$c.jsonl','--write']; app()" > $O/proof_$1_$c.log 2>&1 || { tail -2 $O/proof_$1_$c.log; exit 31; }; grep "cell-proof:" $O/proof_$1_$c.log | cut -c1-200; done; }
# Stale filing checks: fsn.filing_check is written at FSN load by that day's checker and the proof reads it. Re-run the
# current checker over the company's filings and replace only the filings whose verdicts changed (idempotent), so a
# checker improvement reaches the proof (cf_parts_eq_change through the filer's calc tree: ~2,000 top-1,000 cells OPEN on
# old-checker fails, 2026-12-21). A failure is fatal (exit 16, as in stage 4): no proof against checks that could not be
# refreshed.
PGOPTIONS=$PG $PY -m scrooner_pipeline.fsn_store.checks --company-ids $IDS --apply > $O/checks_refresh.txt 2>&1 || { echo "filing-check refresh FAILED: nothing proved"; tail -3 $O/checks_refresh.txt; exit 16; }
grep "filing-check refresh" $O/checks_refresh.txt | cut -c1-220
: > $DIRTY  # from here canonical_fact may change (see rebuild_display)
plan a; proof a
PGOPTIONS=$PG $PY -m scrooner_pipeline.jobs.map era-guard --company-ids $IDS --apply > $O/guard.txt 2>&1 || { tail -3 $O/guard.txt; exit 41; }
plan b; proof b
# The rows as this run left them: a certified restore below puts back only what the run changed and nobody has changed
# since. Without the snapshot a restore replaces the rows it covers with the before image; when that is the company restore,
# the flow line says restore=whole_company_fallback company=<cik>.
AFTER=(--after-dir $O/ai)
PGOPTIONS=$PG $PY -m scrooner_pipeline.jobs.map rows-image --company-ids $IDS --dir $O/ai > $O/ai.txt 2>&1 || { tail -3 $O/ai.txt; echo "rows-image failed: a certified restore overwrites rows written since the before image"; AFTER=(); }
# The export reads inside `set transaction read only` (mapper/top100_coverage.py main), so the process is no longer forced
# read-only by PGOPTIONS: --write-display-state upserts analytics.cell_display_state (0130) on its own connection, one
# transaction per exported company. The held re-export below writes it again so the table matches the final state.
# --company-ids: this job exports ONLY its own company (scale plan 2026-11-17 section 6 item 1; the full export was ~5 of
# the 8 chain minutes and O(N^2) over a run). The publish job merges the rows into the committed files on main.
mkdir -p $O/coverage; PYTHONPATH=pipeline/src $PY pipeline/scripts/top100_coverage.py $O/coverage --write-display-state --company-ids $IDS ${RANK_SRC[@]} > $O/coverage.txt 2>&1 || { tail -3 $O/coverage.txt; exit 51; }
rm -f $DIRTY
# Certified-company regression guard: a certified company (approvals/<TICKER>-certificate-*.md on main) must keep every
# certified cell (PROVEN/REASON/DERIVED, same shown_value) that is not withdrawn. On a regression the rows of the regressed cells are
# restored from the first rewrite's before-image (bi_a), the proof is re-run so verdicts match, and the guard is asked again; a cell
# that still regresses (its value comes from other rows) restores every row the run changed for the company, and the guard is asked a
# third time. The flow line says HELD_CERTIFIED (cells), HELD_CERTIFIED_COMPANY (company) or GUARD_ERROR (still regressed: fail closed).
# Approver re-cert token (CERT-REGISTRY rulings 2026-11-21 item 15): approvals/recert/<TICKER>-<date>.md newer than the latest
# certificate lets the company through the guard once (scripts/ci/recert_token.py; consumed when a newer certificate exists).
# The guard is skipped, the new state stays, the gate runs, and the flow line carries RECERT_TOKEN=<path> for the request.
typeset -A HELD FALLBACK
# restore_hold <company_id> <cik> [--cells-from report]: before-image rows back, proof and export re-run; 1 = HELD says why
restore_hold() {
  : > $DIRTY
  PGOPTIONS=$PG $PY -m scrooner_pipeline.jobs.map restore-before-image --company-id $1 --dir $O/bi_a ${AFTER[@]} --apply --keep-source-kind "${@:3}" > $O/restore_$1.txt 2>&1 || { tail -3 $O/restore_$1.txt; HELD[$1]=RESTORE_FAILED; return 1; }
  cut -c1-220 $O/restore_$1.txt
  PGOPTIONS=$PG $PY -c "import sys; from scrooner_pipeline.jobs.proof import app; sys.argv=['p','run','--ciks','$2','--report','$O/proof_held_$2.jsonl','--write']; app()" > $O/proof_held_$2.log 2>&1 || { tail -2 $O/proof_held_$2.log; HELD[$1]=REPROOF_FAILED; return 1; }
  mkdir -p $O/coverage_held; PYTHONPATH=pipeline/src $PY pipeline/scripts/top100_coverage.py $O/coverage_held --write-display-state --company-ids $IDS ${RANK_SRC[@]} > $O/coverage_held.txt 2>&1 || { tail -3 $O/coverage_held.txt; exit 52; }
  rm -f $DIRTY
}
# guard_again <company_id> <certified_csv> <report>: the guard over the held re-export; its exit code
guard_again() {
  $PY -m scrooner_pipeline.jobs.map certified-guard --company-id $1 --certified-csv $2 --coverage-csv $O/coverage_held/top100-coverage.csv --report $3 > $O/guard_again_$1.txt 2>&1
}
for c in ${(s:,:)IDS}; do
  # a failed lookup is GUARD_ERROR (fail closed): an empty ticker matched no certificate and skipped the guard
  tk=$(q "select primary_ticker from core.company where id = $c") && ck=$(q "select cik from core.company where id = $c") || { HELD[$c]=GUARD_ERROR; continue; }
  # (N) on an array glob: no certificate -> empty array -> skip (a bare `ls` of an empty glob lists the cwd instead)
  certs=(data-team/strategy/approvals/${tk}-certificate-*.md(N)); cert=${certs[-1]:-}
  [ -n "$cert" ] || continue
  # certified = at least one cell of the standing certificate is not withdrawn (certified_guard.is_certified, the rule of
  # the report headline, certification/cert_state.py): latest registry verdict PASS, latest certificate in the database
  # matching its coverage sha. A certificate md alone does not hold the company (MSFT canary false hold 2026-12-05)
  # a failed check is GUARD_ERROR (fail closed), never a silent skip of a certified company
  cs=$($PY -c 'import sys
from scrooner_pipeline.db.connection import get_connection
from scrooner_pipeline.mapper.certified_guard import is_certified
with get_connection() as k:
    print("yes" if is_certified(k, int(sys.argv[1])) else "no")' "$c" 2> $O/certified_$c.err) || { tail -2 $O/certified_$c.err; HELD[$c]=GUARD_ERROR; continue; }
  [ "$cs" = yes ] || { echo "certificate $cert: no standing certified cell (not PASS, not loaded or withdrawn), not guarded"; continue; }
  tok=$(python3 -I scripts/ci/recert_token.py --ticker "$tk" 2>/dev/null) && [ -n "$tok" ] && { echo "certified $tk: re-cert token $tok, guard skipped once"; HELD[$c]="RECERT_TOKEN=$tok"; continue; }
  ccsv=$(grep -oE "data-team/strategy/certification/$tk-coverage-[0-9-]+\.csv" $cert | head -1)
  [ -n "$ccsv" ] && [ -f "$ccsv" ] || { echo "certified $tk: certified csv not found in $cert"; HELD[$c]=NOCSV; continue; }
  mkdir -p $S/regressions; rp=$S/regressions/$tk-$(date -u +%Y%m%dT%H%M%SZ).csv
  $PY -m scrooner_pipeline.jobs.map certified-guard --company-id $c --certified-csv $ccsv --coverage-csv $O/coverage/top100-coverage.csv --report $rp > $O/guard_$c.txt 2>&1; g=$?
  head -3 $O/guard_$c.txt | cut -c1-220
  if [ $g -eq 1 ]; then
    restore_hold $c $ck --cells-from $rp || continue
    guard_again $c $ccsv ${rp%.csv}-after.csv; g=$?
    if [ $g -eq 0 ]; then
      HELD[$c]=HELD_CERTIFIED
    else
      echo "certified $tk: restoring the regressed cells was not enough (guard exit $g), restoring the company's rows"
      [ ${#AFTER} -gt 0 ] || FALLBACK[$c]="restore=whole_company_fallback company=$ck"
      restore_hold $c $ck || continue
      guard_again $c $ccsv ${rp%.csv}-company.csv; g=$?
      if [ $g -eq 0 ]; then HELD[$c]=HELD_CERTIFIED_COMPANY
      else head -5 $O/guard_again_$c.txt | cut -c1-220; echo "certified $tk: still regressed after the company restore (guard exit $g)"; HELD[$c]=GUARD_ERROR; fi
    fi
  elif [ $g -ne 0 ]; then HELD[$c]=GUARD_ERROR; fi
done
CV=$O/coverage; [ -f $O/coverage_held/top100-coverage-summary.csv ] && CV=$O/coverage_held
# Verifier self-check (founder 2026-11-22: "why were these gaps not found before?"): the verifier's own checks
# (certify_display: gate, badges, hide classes, hidden rows/years, drawn + derived + debt cells; read-only on fsn.*) run on
# every company's export here, not only after it reaches 0 OPEN. Each failure becomes an OPEN cell with the check's reason
# in $CV (export, open-shown file, summary), so gate_ready below means "would pass the verifier's mechanical checks".
# Checks that cannot run mark the company not gate-ready (exit 3); the chain itself never stops here.
for c in ${(s:,:)IDS}; do
  ck=$(q "select cik from core.company where id = $c") || { echo "company lookup failed"; exit 14; }
  PYTHONPATH=pipeline/src $PY pipeline/scripts/certify_display.py --self-check-dir $CV --company-id $c --cik $ck > $O/selfcheck_$c.txt 2>&1; sc=$?
  # 3 = the checks could not run and the company is already marked not gate-ready; any other failure left the export
  # as it was (gate_ready would pass unchecked)
  [ $sc -eq 0 ] || { tail -2 $O/selfcheck_$c.txt; [ $sc -eq 3 ] || exit 53; }
  grep "verifier self-check" $O/selfcheck_$c.txt | cut -c1-220
done
for c in ${(s:,:)IDS}; do
  line=$(python3 -c "
import csv
for r in csv.DictReader(open('$CV/top100-coverage-summary.csv')):
    if r['company_id']=='$c':
        print(r['ticker'], 'shown %s/%s %s open=%s' % (r['shown_values'], r['shown_cells'], r['pct_shown_values'] or '-', r['open_shown']), ('GATE_READY' if r['gate_ready']=='yes' else 'NOT_GATE_READY') + (' VERIFIER_CERTIFIED' if r['verifier_certified']=='yes' else ''))") || { echo "result line failed for company $c"; exit 54; }
  echo "$(date -u +%H:%MZ)\t$c\t$line${HELD[$c]:+ ${HELD[$c]}}${FALLBACK[$c]:+ ${FALLBACK[$c]}}${PLAN_ERR[$c]:+ ${PLAN_ERR[$c]}}" | tee -a $S/flow_results.tsv
done
rebuild_display  # a failed re-proof after a certified restore leaves the marker; rebuild while the worktree exists
# a company whose last tagmap-plan pass errored fails the flow: its error lines go last (the orchestrator reads the tail)
[ ${#PLAN_ERR} -eq 0 ] || { echo "TAGMAP_ERROR: tagmap-plan wrote nothing for ${(kj:,:)PLAN_ERR}"; grep -hE "^tagmap-plan b " $O/plan_errors.txt | sed 's/^tagmap-plan b /TAGMAP_ERROR /'; exit 22; }
echo DONE
