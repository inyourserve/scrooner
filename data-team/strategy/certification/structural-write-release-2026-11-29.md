# Structural write: release note and dry run (2026-11-29)

Stage 3 Resolve, M1. For Ritwik's switch review (founder rule: Ritwik reviews the one switch). Nothing was flipped.
All numbers come from read-only sessions (one connection, `default_transaction_read_only=on`, statement_timeout set)
on 2026-11-28 between 19:00Z and 19:35Z, with origin/main code at b2d3956f5. Top100-flow run 46174337050 was still
writing companies during the measurement, so the numbers are a snapshot.

## 1. What holds the write

- **No flag or config holds `structural-load`.** It runs inside `scripts/top100_flow.sh` (top100-flow.yml, dispatch
  only, also dispatched by top100-auto-trigger.yml while `AUTO_LOOP=true`). It last ran on 2026-11-28 and its rows are live.
- **What is held is the M1 nightly write**, gated on "155 top-100 DISAGREE cleared + the founder's typed words"
  (data-team/PIPELINE.md section 7; memory note "Review response 2026-11-21"):
  - repo variable `FSN_NIGHTLY_STAGE` = `load` (set 2026-11-28 18:30Z), not `write`, so
    pipeline-refresh.yml does not run `tagmap-plan --apply`;
  - `HYBRID_NEW_PATH` is unset (off);
  - the `select_write` stage of pipeline-fsn-write.yml runs only when dispatched by hand.
- The census's 70 era_unmapped cells with a resolver value are **not held by the loader**. The loader dry run below
  accepts 64 of the 68 cells we could match and plans **no change** to any of them. The other 4 are refused by the
  loader's own rules: 3 AXP `loans_net` (member part has no stored dimensioned fact) and 1 NEE `interest_income`
  FY2020 (the filing is quarantined because its calc check FAILs). 12 of the 64 are text_stated or stated_zero
  (CVX/TMUS DPS), which never get a map row and are served only through `structural_direct`.
  In the live export at 19:07Z, 66 of the 68 are still BLANK with reason era_unmapped. So the gap sits in the serve and
  guard step (tagmap-plan, structural_direct, era-guard: "not backed by the cell proof"), not in the structural write.
  Turning on `FSN_NIGHTLY_STAGE=write` would not serve them.

## 2. Gate condition: DISAGREE (live export 2026-11-28T19:07Z, `pipeline/scripts/top100_coverage.py`)

| Measure | Count |
|---|---|
| Top-100 template cells whose latest cell_proof verdict is DISAGREE | 129 (16:55Z export: 130) |
| of which a value is served (SHOWN_VALUE) | 2: ORCL cost_of_revenue FY2024 (15,143,000,000); CRM total_debt FY2018 (2,233,015,000) |
| of which the row is shown with no value (OPEN) | 127 |

The figure of 4 measured by another session is not reproduced here. The literal gate (155 DISAGREE cleared) is not
met: 129 remain, although only 2 of them serve a value.

## 3. Dry run of `structural_loader.load(apply=False)`, top-100 (96 companies with claims)

70,718 claims and 1,695 rejects. The run took 161 s. Live structural rows: 52,186. Planned: 52,177. Row diff: 34 removed, 27 added, all in
4 companies. The cause is resolver refreshes .93.d8 and .93.d9, which landed after the flow had loaded these companies.

| Company / data point | Cells | Now | After the write |
|---|---|---|---|
| AMZN cf_ar_change FY2015-25 | 11 | OPEN, not_in_template | new value (IncreaseDecreaseInAccountsReceivableAndOtherOperatingAssets) |
| XOM cf_ap_change FY2015-25 | 11 | OPEN, not_in_template | new value (IncreaseDecreaseInAccountsPayable) |
| T cf_inventory_change FY2022-25 | 4 | OPEN, not_in_template | new value (IncreaseDecreaseInOtherOperatingAssets) |
| T cf_inventory_change FY2015-21 | 7 | OPEN, not_presented | reason row dropped: the loader refuses a false reason because the filing's column holds a value; the cell stays open |
| NEE cf_ar_change FY2015 | 1 | PROVEN -90,000,000 | same value; the row changes from not_in_template to concept |

- **Cells changed: 34.** That is 26 new values where nothing is served now, 7 reason rows dropped and 1 relabel with the same value.
- **Red flags: 0.** No currently served PROVEN value changes.
- **Review items for Ritwik (perimeter, not proof):** T maps cf_inventory_change to IncreaseDecreaseInOtherOperatingAssets,
  and AMZN maps cf_ar_change to a tag that includes other operating assets. The 26 new values have no cell_proof
  row yet, so they serve only after `proof --write`.

## 4. Ask

Ritwik: review the one switch (`FSN_NIGHTLY_STAGE=write` + `HYBRID_NEW_PATH=on`) against sections 2 and 3. Separately,
the 70 era_unmapped cells need a serve and guard fix (era-guard and structural_direct), not this switch.

## 5. Prerequisites for the approver's conditions 1 and 2 (2026-11-29, Stage 3 Resolve, M1)

**Condition 1, the two served DISAGREE cells. Both served values are right; the proof was wrong.** Read on sec.gov:
- ORCL cost_of_revenue FY2024 = 15,143,000,000. FY2024 10-K 0000950170-24-075605 R4: cost lines 9,427 + 891 + 4,825 =
  15,143, inside "Total operating expenses 37,608" (us-gaap:CostsAndExpenses, the served opex); OI 15,353 = 52,961 - 37,608.
  The hand-fallback identity took revenue - cost of revenue - opex and subtracted the cost lines twice (210 vs 15,353).
  Fix: `proof/identities.py` uses revenue - opex = OI, with no cost-of-revenue operand, when the served opex is the single
  CostsAndExpenses total (the live population with no GP: 6 such cells tie that way, 0 the other way).
- CRM total_debt FY2018 = 2,233,015,000. FY2018 10-K 0001108524-18-000011: R2 debt 1,024,717 + 694,781 = 1,719,498
  (R67); R96 "Present value of capital lease obligations 295,317"; R79 "Capital lease obligation, current 102,539"
  is a part of the 295,317; financing obligation 218,200 (text). The perimeter judged the map claim (LTD current +
  noncurrent) and not the text_stated read, so it called the current lease part missing. Fix: `proof/perimeter.py`
  adds the elements the text_stated locator names, and a claim that names a lease family's total carries its parts.
- Both fixes are new proof rules, `identity_costs_and_expenses` v1 and `perimeter_family_total` v1 (legacy_version
  0), so a rule-scoped `proof --write --only-stale` re-proves only the cells that ran them. I ran the proof read-only
  for ORCL and CRM. With origin code, both cells were DISAGREE. With the fix, CRM total_debt FY2018 and all four ORCL
  FY2024 IS cells (revenue, cost of revenue, opex, OI) are PROVEN, and no other verdict changed.
- Display path: `top100_coverage.apply_display` no longer shows a stated or text-stated value whose proof says DISAGREE.
  The cell is OPEN until the proof agrees. Until someone runs `proof --write` for ORCL and CRM (not done here: no DB
  writes), the two cells export as OPEN. After that run they are PROVEN and show again.

**Condition 2, badges.** `metrics/registry.badge_for` now applies the structural rule (ruling 2026-11-14,
OTHER_BEYOND / WITHIN, now one copy in the registry that the resolver's `apply_label_beyond` imports). If a mapped
value is one printed face line and its label names more than the data point, the badge is
`combined:<printed label>`, whether or not the row has a combined: flag. A note fact or a multi-node value is
excluded, so a quoted face label can't badge a different line. The live resolver output changes 0 badges. With
the combined: flags stripped, the rule gives the same badge on all 27 value cells below. **XOM is not the plain
line.** Every XOM 10-K since FY2014 prints "Accounts and other payables" (fsn.line plabel; resolver flag
combined:...), so XOM gets a combined badge too.

**Dry run** (`structural_loader.load(apply=False)` with origin/main code, read-only session, 2026-11-29). Input: the
AMZN, XOM, T and NEE resolver files. The results: 2,591 claims, 177 rejects, 0 blocked. **The 26 value rows of
section 3 are already live**: top100-flow wrote them on 2026-11-28 after the measurement in section 3, and every
company_tag_map structural row carries created_at 2026-11-28. Their cell_proof rows are still to come (condition 3).
**Correction (re-review, 2026-11-29).** The "21 row removals" in the first version of this section were an error in
my diff script, not in the plan. The script compared the live structural rows with the loader's inserts, but the
loader only deletes rows whose (company, concept) pair is in the load (`plan.own_delete` + `plan.deletes`; any other
row is kept as it is). T total_liabilities and XOM operating_expenses carry only text_stated filing reads now
(T-2026-11-21, XOM-2026-11-22). Those reads never get a map row (`stated_zero_direct_only`; served by structural_direct
with their quote), so neither pair is in the load and their live rows are never touched:
- T FY2016-25 keep their reason rows and their values, served text_stated and PROVEN.
- XOM FY2015-25 keep their `line_presented_combined` rows, and the cells stay OPEN.
There is no user-visible change for either. Re-run with the corrected diff (deleted rows not re-inserted the same,
compared on concept, decision, reason class, tag, sign and era; the stored statement code UN vs the loader's CI is the
same row): **0 rows removed, 0 added, 0 over a PROVEN cell** in AMZN, XOM, T and NEE (2,591 claims, 177 rejects,
0 blocked). The resolver ticker XOM resolves to CIK 0002115436 (ExxonMobil Holdings Corp, company 5351), which Ritwik
confirmed is correct.

**NEE badge label (re-review item 4).** The FY2016-25 filing read wrote `badge=combined:Current assets. From the FY2016
10-K NEE prints ...`, so the reader's note leaked into the badge. Fix: `registry.badge_label` ends the label at the
first sentence break (a period after a lowercase letter or ')' and before a capitalised word, so 'U.S. Treasury' keeps
its abbreviation). badge_for applies it to every combined: flag, and filing_reads.badge_flag uses it for new reads.
NEE cf_ar_change FY2016-25 now badge as `combined:Current assets`.

The planned badge per cell:

| Cell | Value | Printed line (serving 10-K) | Planned badge |
|---|---|---|---|
| AMZN cf_ar_change FY2015 | 1755000000 | Accounts receivable, net and other (0001018724-16-000172) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2016 | 3367000000 | Accounts receivable, net and other (0001018724-17-000011) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2017 | 4786000000 | Accounts receivable, net and other (0001018724-18-000005) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2018 | 4615000000 | Accounts receivable, net and other (0001018724-19-000004) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2019 | 7681000000 | Accounts receivable, net and other (0001018724-20-000004) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2020 | 8169000000 | Accounts receivable, net and other (0001018724-21-000004) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2021 | 18163000000 | Accounts receivable, net and other (0001018724-22-000005) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2022 | 21897000000 | Accounts receivable, net and other (0001018724-23-000004) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2023 | 8348000000 | Accounts receivable, net and other (0001018724-24-000008) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2024 | 3249000000 | Accounts receivable, net and other (0001018724-25-000004) | `combined:Accounts receivable, net and other` |
| AMZN cf_ar_change FY2025 | 7333000000 | Accounts receivable, net and other (0001018724-26-000004) | `combined:Accounts receivable, net and other` |
| XOM cf_ap_change FY2015 | -7471000000 | Increase/(reduction) - Accounts and other payables (0000034088-16-000065) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2016 | 915000000 | Increase/(reduction) - Accounts and other payables (0000034088-17-000017) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2017 | 5104000000 | Increase/(reduction) - Accounts and other payables (0000034088-18-000015) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2018 | 2321000000 | Increase/(reduction) - Accounts and other payables (0000034088-19-000010) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2019 | 3725000000 | Increase/(reduction) - Accounts and other payables (0000034088-20-000016) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2020 | -7142000000 | Increase/(reduction) - Accounts and other payables (0000034088-21-000012) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2021 | 16820000000 | Increase/(reduction) - Accounts and other payables (0000034088-22-000011) | `combined:Increase/(reduction) - Accounts and other payables` |
| XOM cf_ap_change FY2022 | 18460000000 | Accounts and other payables increase/(reduction) (0000034088-23-000020) | `combined:Accounts and other payables increase/(reduction)` |
| XOM cf_ap_change FY2023 | -4727000000 | Accounts and other payables increase/(reduction) (0000034088-24-000018) | `combined:Accounts and other payables increase/(reduction)` |
| XOM cf_ap_change FY2024 | 5627000000 | Accounts and other payables increase/(reduction) (0000034088-25-000010) | `combined:Accounts and other payables increase/(reduction)` |
| XOM cf_ap_change FY2025 | -222000000 | Accounts and other payables increase/(reduction) (0000034088-26-000045) | `combined:Accounts and other payables increase/(reduction)` |
| T cf_inventory_change FY2015 | - | - (0000732717-16-000147) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2016 | - | - (0000732717-17-000021) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2017 | - | - (0000732717-18-000009) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2018 | - | - (0001193125-19-045608) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2019 | - | - (0001562762-20-000064) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2020 | - | - (0000732717-21-000012) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2021 | - | - (0000732717-22-000015) | `none (OPEN: not_presented reason refused, no value)` |
| T cf_inventory_change FY2022 | 674000000 | Inventories, prepaid and other current assets (0000732717-25-000013) | `combined:Inventories, prepaid and other current assets` |
| T cf_inventory_change FY2023 | 642000000 | Inventories, prepaid and other current assets (0000732717-25-000013) | `combined:Inventories, prepaid and other current assets` |
| T cf_inventory_change FY2024 | 383000000 | Inventories, prepaid and other current assets (0000732717-25-000013) | `combined:Inventories, prepaid and other current assets` |
| T cf_inventory_change FY2025 | 460000000 | Inventories, prepaid and other current assets (0000732717-26-000120) | `combined:Inventories, prepaid and other current assets` |
| NEE cf_ar_change FY2015 | -90000000 | Customer and other receivables (0000753308-16-000337) | `combined:Customer and other receivables` |
| NEE cf_ar_change FY2016 | 146000000 | filing read, text_stated (0000753308-19-000039) | `combined:Current assets` |
| NEE cf_ar_change FY2017 | 333000000 | filing read, text_stated (0000753308-20-000021) | `combined:Current assets` |
| NEE cf_ar_change FY2018 | 631000000 | filing read, text_stated (0000753308-20-000021) | `combined:Current assets` |
| NEE cf_ar_change FY2019 | -123000000 | filing read, text_stated (0000753308-20-000021) | `combined:Current assets` |
| NEE cf_ar_change FY2020 | 364000000 | filing read, text_stated (0000753308-23-000019) | `combined:Current assets` |
| NEE cf_ar_change FY2021 | 1267000000 | filing read, text_stated (0000753308-23-000019) | `combined:Current assets` |
| NEE cf_ar_change FY2022 | 1340000000 | filing read, text_stated (0000753308-23-000019) | `combined:Current assets` |
| NEE cf_ar_change FY2023 | -58000000 | filing read, text_stated (0000753308-26-000015) | `combined:Current assets` |
| NEE cf_ar_change FY2024 | 382000000 | filing read, text_stated (0000753308-26-000015) | `combined:Current assets` |
| NEE cf_ar_change FY2025 | 920000000 | filing read, text_stated (0000753308-26-000015) | `combined:Current assets` |
