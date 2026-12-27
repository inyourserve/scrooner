# Recast follow-ups (X228, decision 12) approver review: PASS with conditions, 2026-12-26

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head bfa682047 (work/fsn/recast-followups).

Scope: 128 cash-flow values at 72 companies, 99 of them at 56 companies under decision 12 (`.runs/recast-popdiff/REPORT.md`, on the founder's Mac). The rules reviewed:
- A single printed ...ContinuingOperations line, with no printed discontinued line and the column tying to its own cash change, is the section total. It is badged `as_printed:latest print`, or `restated` when a footnote of the column says restated/recast (and not "not restated"). It is never badged as a sum.
- A discontinued figure the later cash-flow statement does not print is never summed.
- A memo discontinued line below the cash change, summed by no calc parent, is not a part (BGMS).
- Acceptance time breaks a tie only for two later filings of the same filing date (LFT).
- An unchanged 10-K/A repeat keeps the original as the source.

Evidence:
- Decision-12 sample: 10 of 10 RIGHT against the filings (preparer, `.runs/2026-12-26-decision12-verify.md`). SUPN and PLD were checked earlier.
- CI green (preparer).
- Approver run: data-team/tags/line_map/tools/test_x228_recast.py and test_one_filing_per_period.py, 62 passed. Mutations, all caught:
  - acceptance time breaking any date tie;
  - an unprinted discontinued figure summed;
  - the cash-change tie of section_print_is_complete removed;
  - a "not restated" footnote counted as restated;
  - a memo discontinued line summed.

Conditions before the live serve:
1. The 2 company-years that LOSE their cash-change tie (ADC, rounding; DBRG, its own column) are reported with their figures: each section value before and after, the printed cash change, and the column's rounding unit.
   - ADC is acceptable only if the miss is within that column's rounding.
   - If a lost tie comes from one year's sections taken from different filings (some from the later column, some from the own column), that mixes vintages inside one cash identity and is not served until fixed.
2. net_change_in_cash and fcf follow their inputs on one perimeter (doc 02 definition ruling 6 of 2026-12-26). Any derived cell whose inputs now come from different vintages or perimeters is listed.
3. Any value on a certificate cell: none today (every certificate is withdrawn or FAIL), so no certificate action.

Verdict: PASS for merge, on Dhairya's reviewer's go. The live serve waits for conditions 1 and 2.

## Serve conditions, rulings (approver, 2026-12-26), on `.runs/2026-12-26-recast-preserve-conditions.md`

- ADC FY2014: agreed, NOT served until the structural fix lands: one year's cash-flow sections all from one filing column. Its test: ADC FY2014, all three sections from 0001144204-17-010652, tie exactly.
- DBRG FY2015: option (i), serve. All inputs come from one filing (0001679688-18-000008). The -75,412K gap is a line the filing PRINTS on its cash-flow face, "Cash held by investment entities consolidated", so the statement reconciles on its own terms. The tie check is generalized, not special-cased:
  - a line printed on the same cash-flow statement and column, between the section totals and the net change (like the FX effect), is a reconciling part of the tie;
  - net_change_in_cash serves the printed net-change line;
  - the sections carry no badge for it;
  - a test covers DBRG FY2015 tying with the line and failing without it.
- Derived cells with mixed inputs: the 22 mixed-perimeter fcf-family cells and the ~19 vintage-mixed cells (INRE FY2014 included) are held as proposed. The 217 single-column cells are fine.
- Before the refresh is switched back on, the same check covers the Q4, TTM and growth cells of the 72 changed companies. Companies outside the 72 are out of scope: none of their inputs change.

## Recast serve gate: head 58995454f (work/fsn/recast-serve-gate), approver 2026-12-27: PASS, with two pre-serve samples

CI green (52015196748, 52015196757), mypy clean, no DB writes.

Rule: a net-change-in-cash cell serves only when it equals ending less beginning cash printed in the same column of the latest eligible print. Candidates (with or without FX, older or finer print) are chosen by that tie, never by tag or precision; with no tie it holds as `net_change_does_not_tie_cash_roll`.
- Resolver rows cite the FSN line (the approver's 3 FSN conditions; doc 02 interpretation e8175682b).
- Non-USD sections hold as `printed_currency_mismatch`.
- The earlier ADC (one column per year), DBRG (printed reconciling line) and derived-cell conditions are carried in.

Evidence:
- Verify-4 (seed 20261229): 0 of 20 served wrong, all filing-checked. The 7 earlier failures are fixed (VATE, MPT, SOBR, FMBM, CEIN, BRT, POST).
- Zero stratum 4 of 4; changes over $1M 4 of 4.
- Approver run of test_x228_recast, test_derived_vintage_wiring and test_usd_guard: 135 passed. Mutation "every comparison ties": caught (5).

Recount (39,296 cells): 1,428 holds (489 do-not-tie), 8,954 differ from main by more than $1M, 185 served zeros.

Before serve:
1. The cited-printed-line branch (resolver rows citing an FSN line) has had no verifier sample. Read 5 cells that take it.
2. The served zeros (185) are checked as their own stratum at 10 more cells, stratified by company (the zero-stratum rule after the debt incident). 0 wrong is required.

Over-holds (167 new do-not-tie, 6 of 8 sampled holding a right value) are safe side and queued as the next batch. URG and CODA are under X269.

Verdict: PASS for merge. Serve after samples 1 and 2.

### Pre-serve status (approver, 2026-12-27)

From `.runs/2026-12-27-recast-preserve-verify.md`:
- Condition 2 is MET: 10 of 10 served zeros RIGHT, one per company (OTTR, TCRI, BGSF, AB, ATMU, CRNC, NPHC, EMBC, ASIX, YORW). Each prints 0 or a dash and the roll ties to 0; OTTR, CRNC and NPHC were read on the HTML face.
- Condition 1 cannot be sampled yet: no resolver file carries `printed_net_change` (the writer, 96f9b80d8, is newer than the latest resolver refresh, 8b2c90baf), so the FSN path serves nothing today.

Ruling:
- The FACTS path may serve now. It is the path verify-4 (0 of 20 wrong) and the zero stratum covered.
- The FSN cited-printed-line path does not serve until a verifier has read 5 flagged cells after the next resolver-data-refresh on a post-merge head, with 0 wrong.

## Recast tie tolerance: head fef5762fb (work/fsn/recast-tie-tolerance), approver 2026-12-27: PASS, one serve condition

This replaces the failed 6fd588f03. CI green (52036355288, 52036355284), mypy clean.

Rule: net_change_in_cash includes FX.
- With a nonzero printed FX line, the candidate is the ex-FX line plus FX, and it must tie to the cash roll within 1 unit at the same precision. A printed FX-inclusive line may tie within 1 unit.
- A built-up figure serves only on an exact tie when no printed figure ties.
- The 1.5-unit allowance is gone.
- The pick is deterministic (FSN face order and section sums), with a shuffle test.

Evidence:
- Verify-2: all 12 cells that differ from main were filing-checked, 0 served-wrong. That covers the fixtures YOU FY2023 and CLF FY2024, 5 changed values (main had SYNA, CCI FY2018 and KD FY2019 wrong) and 3 newly served.
- Determinism holds across seeds and orders.
- Blank stratum: 4 new holds, none wrong.
  - Coverage misses, queued on the roll-extensions batch: THG FY2025; CCI FY2017, whose FX facts are non-authoritative, so not adding them is the hard rule working; JFIL FY2016, where main's 0 was right but a later 10-K misprints the opening cash.
  - DBMM FY2016 holds correctly.
- Approver run of test_x228_recast and test_derived_vintage_wiring: 134 passed. Mutations widening the tie to 1.5 and to 2 units are caught.

Condition before serve: quarters and Q4 are untested. Filing-check 5 quarter or Q4 net-change cells that differ from main, at least 2 of them Q4. 0 wrong is required.

It serves only through the single recast gate (FSN 5-cell sample, then the drain).

Verdict: PASS for merge.

### Tie-tolerance quarter condition: MET (approver, 2026-12-27)

The verifier ran both heads' production calculate path read-only, capturing rows before any write: fef5762fb (merged as 553488826) vs main 746166239 (`.runs/2026-12-27-recast-tie-quarter-verify.md`, local).
- Scope: the 87 change-list companies plus 400 random ones (seed 20261227), 15,372 quarter and Q4 net_change_in_cash cells. 0 differ.
- Control: the same harness finds exactly verify-2's 11 differing FY cells with the same values, so it does see the branch's changes. DBMM FY2016 is incomplete on both heads.

The condition asked for quarter cells the change moves. It moves none in the companies where every FY difference lies, so the condition is met; there was nothing wrong to find. The full 5,114-company run is not required.

Side issue on both heads (existing, not this change): SYNA Q4 FY2026 serves 37.7M ex-FX with the "excludes FX effect" badge, while FY less 9M is 38.1M FX-inclusive. The badge keeps it truthful, but the quarters do not sum to the FY on one basis. Routed to roll-extensions.
