# X243 (D&A impairment guard, X241-X243) approver review: PASS with conditions, 2026-12-26

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head 1e41429f9 (work/fsn/x243-structural).

Rule: a D&A cell whose cash-flow or statement line label (or element) names impairment or a write-down is HELD (da_impairment_in_line). It is released only by:
- a filing-tagged zero long-lived impairment for that period (undimensioned, of the broad classes; goodwill alone does not count, and any non-zero blocks it);
- a filing read recorded in rules/da_impairment_reads.csv (nil statement, or a printed pure D&A total, valid only for the figure it read);
- an income-statement D&A total printed beside its impairment lines that, with them, makes the cash-flow figure.

It fails closed (x243_impairment_unverified) when the filing or line cannot be read. Quarters are covered, including Q4 of a held FY. The tagged impairment amount is never subtracted, and debt-cost amortization lines are excluded.

Evidence:
- Verifier read 10 of the 47 served note cells: 9 WRONG, all including impairment (`.runs/2026-12-26-da-impairment-verify.md`).
- Of 98 exposed cells: 80 held, 10 served, 8 on a printed total. Filing-checked releases: DCOY 2022, TTC 2016, AMCR 2020, RRC 2018, CG FY2018; 6 more are being read.
- Approver run of data-team/tags/line_map/tools/test_x241_x243.py: 50 passed. Mutations, all caught:
  - an unverified cell served (3 tests);
  - a dimensioned zero counted (1);
  - a debt word excluding a depreciation line (1);
  - a filing read applied to another figure (1);
  - "zero tagged" always true (5).
- pipeline/tests/unit/test_x243_hold_display.py could not be run here: it fetches archived files from Storage and needs CI secrets. It relies on CI's green run.

Conditions:
1. The 6 released cells still being read are reported before the live serve. A WRONG among them blocks the serve of that release path until fixed.
2. Over-hold, where statement-line cells stay held even with a tagged zero because those impairment facts are not loaded, is accepted as safe. The follow-up gets a rule id and an owner on the board.
3. Held cells display as "not yet verified" with the reason, never a number or a blank (as tested in test_x243_hold_display). At a certification draw they count as OPEN shown-cell reasons, not as errors.

Verdict: PASS for merge before the drain, on Dhairya's reviewer's go.
