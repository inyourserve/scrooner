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
