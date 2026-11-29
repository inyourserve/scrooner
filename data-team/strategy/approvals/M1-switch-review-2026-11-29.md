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
