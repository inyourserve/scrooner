# Incident: debt-classes merge served total_debt = 0 for 93 cells (2026-12-27)

**Exposure: NONE.** No user saw a wrong zero.

## What happened
- Merge 436406c1f (debt-classes) read an absent consolidated debt fact as a printed dash, so the resolver produced total_debt = 0 for 93 cells at 54 companies. Example: Textron FY2016, where the filing shows 2,777M (Manufacturing group) + 903M (Finance group) = 3,680M (0001104659-17-010809 R4).
- The pre-merge head ebfb6415c left these cells blank.
- Found by the random draw of X265 verify-2 (.runs/2026-12-27-x265-verify.md), not by the debt-classes review. That review's sample had no stratum for cells whose value becomes 0 or blank.

## Exposure evidence (Dhairya, live checks)
1. analytics.cell_display_state: total_debt rows in SHOWN_VALUE with updated_at after 2026-12-26 20:40Z (the merge) = 0 rows.
2. Runs since the merge:
   - pipeline-orchestrator 52005915033 was skipped (ORCHESTRATOR_ON=false).
   - resolver-data-refresh 51998182052 checked out c73a60ded before the merge and has not committed.
   - pipeline-recalc 51996481042 was a dry run at ebfb6415c.
   - nightly pipeline-refresh 51984694238 has no resolver stage.
3. AUTO_RESOLVER_REFRESH=false since 2026-12-26 14:12:22Z.

## Fix
- Hotfix fb25be88c (work/de/debt-member-zero-hotfix) applies Dhairya's rule: a printed zero only when the R page or 10-K face prints 0 or a dash in the consolidated column with no member values. Face segment lines sum as DERIVED with cited parts; dimension-only lines tie or hold.
- The 93 cells end as: 4 Textron values (derived:sum), 85 holds (debt_line_without_value), and 4 quoted printed zeros. 0 are unexplained.
- Verified 0 served-wrong (.runs/2026-12-27-debt-zero-hotfix-verify.md); Ritwik PASS; merged ahead of everything else.
- Cell list: .runs/2026-12-27-debt-zero-hotfix-93.csv (local run file).

## Standing change (Ritwik condition 2)
Every data-changing review samples, as its own stratum, the cells whose served value becomes 0 or blank.

## Follow-ups (on X265)
- Read a printed "—" from the 10-K face when the R page shows an empty cell (4 missed zeros: TTD, STAA, RGLD, GKOS).
- Count "Payable to holders of structured notes" as debt (CIK 1848275).
- Check NBHC repurchase agreements against the doc 02 debt perimeter.
