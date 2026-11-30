# Approver review: M1 switch (`FSN_NIGHTLY_STAGE=write` + `HYBRID_NEW_PATH=on`), 2026-11-29

Reviewer: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Stage 3 Resolve, M1. Reviewed
`data-team/strategy/certification/structural-write-release-2026-11-29.md` (3635129d6). This is a review only. Flipping
the switch is a production write and needs the founder's own typed words in the session that applies it (root CLAUDE.md).

## Recommendation: not yet; three conditions

1. **The gate isn't met.** PIPELINE.md section 7 gates M1 on "155 top-100 DISAGREE cleared". The release note measures 129 left. Two of them serve a value:
   - ORCL cost_of_revenue FY2024 (15,143,000,000)
   - CRM total_debt FY2018 (2,233,015,000)

   A served value whose proof disagrees breaks the founder's 2026-11-16 rule, switch or no switch. Those two must be fixed or opened first.

   If the lanes want the gate restated as "0 served DISAGREE; the other open DISAGREE cells tracked in the exceptions queue", that's a reasonable gate. But it changes a founder gate, so the founder decides it.
2. **The 26 new values need combined: badges before they serve.** I checked the latest 10-Ks in fsn: the cash-flow lines are combined lines, which may show only with their printed label (Dhairya rule, 2bc5a106).
   - T cf_inventory_change uses IncreaseDecreaseInOtherOperatingAssets. T 0000732717-26-000120 prints it as "Inventories, prepaid and other current assets". The badge must be `combined:Inventories, prepaid and other current assets`.
   - AMZN cf_ar_change uses IncreaseDecreaseInAccountsReceivableAndOtherOperatingAssets. AMZN 0001018724-26-000004 prints it as "Accounts receivable, net and other". The badge must be `combined:Accounts receivable, net and other`.
   - XOM cf_ap_change (IncreaseDecreaseInAccountsPayable) is the plain line.

   Please show the planned badge per cell in the dry run. Served as `as_printed`, these cells fail the badge census.
3. **Proof first.** The 26 cells have no cell_proof row. They serve only after `proof --write`, and the next certification draw for AMZN, XOM and T has to cover them.

## What's fine

- Dropping the 7 T FY2015-21 not_presented reason rows is correct. The filing's column holds a value, so a "not presented" reason would be false. The cells stay OPEN until they are resolved with the combined badge above.
- The NEE cf_ar_change FY2015 relabel keeps the same value (-90,000,000). It's fine.
- 0 served PROVEN values change. The 70 era_unmapped cells are in the serve and guard step, not this switch, so they're out of scope here.

## Re-review after 00165e448 (gate restated by the founder 2026-11-29: 0 served DISAGREE, the rest owned in ops.exception_queue)

Checked live (read-only), 2026-11-29.

**Recommendation: not yet. One blocker clears itself once the queued re-prove runs; one needs an answer first.**

1. **Served DISAGREE is 2 right now, not 0.** `analytics.cell_display_state` still shows ORCL (company 5203) cost_of_revenue FY2024 and CRM (3569) total_debt FY2018 as SHOWN_VALUE, and their latest `cell_proof` rows are DISAGREE: ORCL proved 2026-11-21, CRM 2026-11-28 19:42Z. I checked both values against fsn and they are right:
   - ORCL 0000950170-24-075605 R4: 9,427 + 891 + 4,825 = 15,143. Adding the other operating lines gives CostsAndExpenses 37,608.
   - CRM 0001108524-18-000011: 295,317 is the present value of the capital-lease minimum payments, and it includes the 102,539 current portion.

   So the proof was wrong, and the new rules (identity_costs_and_expenses v1, perimeter_family_total v1) are the right fix. The gate is met once `proof --write --only-stale` turns these two to PROVEN, or once apply_display opens them. Re-check before the switch.
2. **T total_liabilities FY2016-25: the dry run removes 10 PROVEN, served values.** All 11 years (FY2015-25) are SHOWN_VALUE with a PROVEN proof today. The release note's "0 PROVEN values change" doesn't hold. Hold T until the removal is explained and either reversed or replaced by values that prove. No write may take a proven, served cell off screen without an evidenced reason.
3. **XOM operating_expenses FY2015-25: 11 removals with no effect on users.** All 11 are OPEN with no proof, so nothing served changes. Explain them in the dry run all the same.
4. **The XOM CIK is correct.** Company 5351 is CIK 0002115436, with predecessor 0000034088 valid until 2026-03-31 in `core.company_history_source`, as doc 02 records (Dhairya 2026-11-13: the successor wins after the holding-company reorganization). It isn't a wrong join.
5. **Badges.** I accept the correction: XOM prints "Accounts and other payables", so its cell is combined too. The NEE badge bug (note text after "Current assets.") must be fixed before NEE's badges are served.
6. **Exception queue:** 155 DISAGREE open, all with an owner lane. That part of the gate holds.

When items 1 and 2 are cleared, I can recommend the switch for every company except NEE, pending the badge fix. Turning it on is still a production write that needs the founder's own words in the applying session.

## Second re-review after ce9954d4f (2026-11-29, live read-only checks)

- **Item 2 closed.** The 21 "removals" came from the dry-run diff script, not the plan. That fits the live state: T total_liabilities FY2016-25 are text-stated, SHOWN and PROVEN, and the loader doesn't touch them. The corrected dry run plans 0 removed, 0 added and 0 over a PROVEN cell.
- **Item 4 closed.** NEE now badges as `combined:Current assets` (registry.badge_label, mutation-checked test).
- **Condition 3 met.** All 26 new annual cells are SHOWN with a PROVEN FY proof: AMZN cf_ar_change 11, XOM cf_ap_change 11, T cf_inventory_change FY2022-25 4. Their DISAGREE and NOT_PRESENTED rows are quarter-grain (Q) proofs of quarterly cells. Correction to my own check: a join on period_end alone, ignoring `period_grain`, at first paired the AMZN FY2023 and T FY2024 annual cells with their Q4 proofs.
- **Item 1: 1 served DISAGREE left.** ORCL cost_of_revenue FY2024 now has a PROVEN FY proof (2026-11-29 08:08Z). CRM total_debt FY2018 (grain I) still has only its DISAGREE proof (2026-11-28 19:42Z) and is SHOWN_VALUE. The gate is met when CRM re-proves PROVEN or is opened.

With CRM cleared, I'd recommend the switch for AMZN, XOM, T and NEE, and for the rest of the top 100 under the same release note. Turning it on is a production write and needs the founder's own words in the applying session.

**Correction (2026-11-29):** the ORCL cost_of_revenue FY2024 PROVEN proof of 08:08Z was written by stale local code, according to scrooner-79, so it doesn't count. ORCL is open again until the main-code re-prove (run 46243269159) writes PROVEN. Item 1 then has two cells to clear, ORCL and CRM, as before.

## Third re-review against the restated gate (doc 02, 2026-11-29 item 2), live read-only, 2026-11-29

- **ORCL and CRM are PROVEN on main code.** CRM total_debt FY2018 (grain I) was proved at 09:49Z. ORCL cost_of_revenue FY2024 (grain FY) was proved at 09:51Z.
- **Gate part 1, "0 served DISAGREE": met.** I counted cells whose latest `cell_proof` row (per company, data point, grain and period) is DISAGREE: 34,516 across every company and grain. None of them is SHOWN_VALUE in `cell_display_state`. The join was checked against a positive control: it matches 1,415 served PROVEN cells for ORCL, CRM and T alone.
- **Gate part 2, "every remaining DISAGREE is an open queue row with an owner": not yet met, though it's a small gap.** 159 template cells (cells with a display-state row) carry a latest DISAGREE proof:
  - 45 have an open DISAGREE:proof row.
  - 90 have an open OPEN:resolver row.
  - **24 have no open queue row of any kind**: 21 OPEN, 2 HIDDEN_YEAR (ORCL gross_profit FY2015-16) and 1 HIDDEN_ROW (company 1196 operating_income FY2016). The list is in `M1-gate-unqueued-disagree-2026-11-29.csv`.

  Non-template DISAGREE proofs (quarterly and companies outside the template) can't be served, and I read them as outside the gate's "remaining DISAGREE". If the founder meant every proof row, the gate needs a different queue design.
- **Earlier conditions:** combined badges are done (ce9954d4f; XOM, T, AMZN, NEE), and the 26 new values are proven before they serve. Both still hold.

**Verdict: not yet.** It passes as soon as the 24 cells have open, owned rows in `ops.exception_queue` (kind DISAGREE, or OPEN for the 21 OPEN cells) and a re-count shows 0 unqueued. I'll re-run the count when told. A pass is still only my recommendation; turning the switch on needs the founder's own words in the applying session.

## Fourth re-review: the requeue (2253ba283, c00e70b1d), 2026-11-30, live read-only

**Gate part 2 is still not met: 19 template DISAGREE cells have no owned open queue row**, out of 159. Part 1 still holds: 0 of the 159 are served.

- **No proof rows were lost.** All 19 still have their latest DISAGREE row, under a `_resolved` name: stockholders_equity_resolved for company 251 FY2015 and FY2017-22, cash_flow_financing_resolved and cash_flow_investing_resolved for 85, cash_and_equivalents_resolved for 108 and 1813, depreciation_and_amortization_resolved for 1236, capex_resolved for 3083, total_debt_resolved for 5261, operating_income_resolved for 1196, and gross_profit_resolved for 5203.
- **Root cause:** `exception_queue.live_disagree_rows` (c00e70b1d) and the requeue note's re-count both join `cell_display_state.data_point = cell_proof.data_point_name` exactly. Most proof rows carry the `_resolved` suffix, so 120 of the 159 template DISAGREE cells never enter the join. That gives the note's "39", and the 19 cells look as if they have no proof row. The test fixtures insert unsuffixed names, so the test couldn't catch it.
- **Fix:** join on `data_point_name in (data_point, data_point || '_resolved')`, or on the shared `certification.model.base_name`. Then add a fixture row named `<dp>_resolved` that the test must queue, and check that it fails without the fix.

## Fifth re-review after 5c8bae3c1 (2026-11-30, live read-only): gate met, switch recommended

- **Part 1:** 0 served DISAGREE.
- **Part 2:** I re-counted with my own join (latest proof per company, data point, grain and period, joined on `data_point_name in (data_point, data_point||'_resolved')` and grain). 159 template cells have a latest DISAGREE proof, **0 served and 0 without an owned open queue row**. The requeue note's 167 is a superset of these.
- **Earlier conditions:** combined badges (ce9954d4f) and proof before serving (all 26 new annual cells PROVEN) still hold.

**Verdict: the restated gate (doc 02, 2026-11-29 item 2) is met, and I recommend the M1 write switch** (`FSN_NIGHTLY_STAGE=write` + `HYBRID_NEW_PATH=on`). This is a review, not an authorization. Flipping it is a production write and needs the founder's own typed words in the session that applies it.

## After the first nightly with the write (pipeline-refresh 46308059205), 2026-11-30, live read-only

- **The gate still holds.** 159 template latest-DISAGREE cells, 0 served, 0 without an owned open queue row.
- **What the write touched:** `analytics.canonical_fact` has 116,307 rows resolved since the switch, 2026-11-29 22:36Z to 2026-11-30 00:46Z, across 506 companies. **None of them belongs to the 6 certified companies** (BMY 215, GILD 1732, JNJ 1164, LRCX 1263, MA 3932, MRK 1182); each company's last resolve predates the switch. Their certified cells are unchanged by the write, so no re-draw is needed.
- **A finding unrelated to the write: LRCX's certificate has drifted from what's served.** 16 cells, weighted_basic_shares and weighted_diluted_shares FY2015-22, are SHOWN_VALUE in certificate c623fcf8ff31 but OPEN in `cell_display_state` since 2026-11-29 10:32Z, probably share counts recast for the 2024 10-for-1 split. Nothing wrong is served, because the cells are open. But 16 certificate rows stay valid for cells that are no longer shown, and registry_check didn't flag them. Proposed: registry_check (and the invalidation function) also compares each valid certificate cell's display with the live display, and invalidates any that differs (reason `stale_display`). LRCX then needs a new coverage and request to be re-certified.
- **Not verified here:** whether the FSN step that timed out left any company half-written. The other lane is checking.
