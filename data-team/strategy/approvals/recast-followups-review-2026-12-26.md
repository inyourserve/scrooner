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
