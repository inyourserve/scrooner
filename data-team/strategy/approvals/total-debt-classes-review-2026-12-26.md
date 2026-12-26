# total_debt classes (X238 and the 2026-12-26 doc 02 total_debt rows) approver review: PASS, 2026-12-26

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head ddbe18de3 (work/de/total-debt-classes), CI 51979160779 green. Dhairya declared it merge-eligible at 0 served-wrong.

Scope:
- overdrafts (bank IN, book OUT, unknown held); royalty narrowing; end-of-term fees;
- related-party notes, with GIX and HCIC as fixtures, as the approver asked;
- other secured financings (KNX, CMCSA); VIE/CIP (IVZ debt part only, badged; APA parenthetical badge);
- dash = 0; note finance leases (AVAV); the WTRG revolver;
- Ford's sum of segments only when it ties to a printed total, else hold;
- a completeness gate on the primary registrant's consolidated facts only.

Each hold class carries its own gap_ code on the served cell (tested). Holds: 131 cells at 33 companies.

Evidence:
- Round 1 found 8 wrong; the re-verify at 0f9d0a165 has all 8 plus IVZ RIGHT.
- Ford (the only change since): FY2021-25 serve badged, FY2020 and earlier hold, and the FY2014 double count is fixed.
- Approver run of the 9 total-debt tool test files: 131 passed. Preparer single-file mutants all caught.

Ruling, balance-sheet-presented segment lines (PACCAR, Lennar):
- A sum of debt lines PRINTED on the balance-sheet face may serve without a printed total, because they are the face's own lines, not a dimensional split. Such a sum is DERIVED, badge `derived:sum(...)` with its parts and R-page lines cited, never PROVEN.
- It is PROVEN only when it ties to a printed total. This matches the class-sum share ruling.
- Dimensional segment splits keep Ford's rule: tie or hold.

Follow-up: the 5 false holds that showed main serving SHORT are X265 (a separate branch). Those short cells are listed for the next draw of each company.

Verdict: PASS for merge.

## Delta cc62c81bf (approver, 2026-12-26): the segment ruling applied, PASS covers it

CI 51983317058 green. New proof rule `segment_parts_tie` v1 (prove.segment_parts_tie, read by the approver).
- A PROVEN sum whose parts are business-segment members becomes UNCHECKED, with the derived:sum badge and cited parts, unless every segmented element ties to a printed calc parent in the same filing, within half a unit per figure.
- Ford (ties to a printed total) stays PROVEN.
- Before this delta the branch would have marked face segment sums PROVEN.
- Preparer: 4 mutants caught (test_proof_segment_parts_tie.py).
- "DERIVED" in the ruling is UNCHECKED plus the derived badge, the same as temp-equity.
- No floor bump and no rule-scoped re-prove yet: the orchestrator is off, and the re-prove waits for the X244/X252 full census review.
- X265 short cells for the next draws: `.runs/2026-12-26-x265-short-cells.csv` (6 cells, 5 companies), received.

## Merge with main: 4bceb38db (approver, 2026-12-26). PASS carries over

A merge of main aba5cff1b into cc62c81bf, CI green (the advisory job only). The approver redid the merge locally.
- The conflicts were exactly the 6 files the preparer named (extract.sql, standard_run.py, CHANGELOG.md, feedback-inbox.md, proof/rules.py, test_detector_version_pin.py). None has conflict markers.
- The code resolutions keep both sides: extract.sql's segments column with the debt keys, standard_run.py's dims/notes/facts lines, and one segment_parts_tie rule in rules.py.
- The only other file differing from the automatic merge is the test_proof_segment_parts_tie.py helper (calc_children populated, as fsn.py loads it), which the preparer named. The mutation check still bites (3 of 4 tests fail with the gate removed).
- The detector pin changed only because main's verdict code now holds SEGMENT_AXES and segment_parts_tie; the floor is the same.

## Head c0f25f69a (approver, 2026-12-27): PASS carries over

Since 4bceb38db, the only branch-only commit is fd0c4b06e. Everything else in 4bceb38db..c0f25f69a is already on main (the main merge d1abd8d73).
- fd0c4b06e adds `if qtrs is None: continue` before the calc-parent tie lookup in prove.segment_parts_tie. find_value reads structure.num[(tag, ddate, qtrs)], which has no None-qtrs keys, so it already returned None there and the tag stayed untied (UNCHECKED). No behaviour change, type-only.
- segment_parts_tie@1 is re-pinned with no version bump. All CI jobs are green, advisory included.
