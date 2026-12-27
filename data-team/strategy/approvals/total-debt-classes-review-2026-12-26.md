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

## HOTFIX fb25be88c (work/de/debt-member-zero-hotfix), approver 2026-12-27: PASS, plus a lesson

The defect: main 436406c1f (debt-classes merged) served total_debt = 0 for 93 cells at 54 companies, because it read an ABSENT consolidated fact as a printed dash (Textron FY2016 0 vs 3,680M). This review's PASS missed it. The tests had no case of a line whose value exists only in member (group) columns, and the round-1/0f9d0a165 verifies did not sample zero-served cells.

The fix (Dhairya's rule):
- zero only from a zero fact (an R page printing a dash or 0 in the consolidated column);
- an absent fact adds a "has no value in this column" flag and holds;
- a face that prints debt only in group columns (LegalEntityAxis), whose group liabilities add up to the consolidated total, sums those columns as derived:sum with cited parts, never PROVEN;
- dimension-only lines tie or hold.

Result for the 93: 4 Textron derived sums, 85 holds (debt_line_without_value), and 4 printed zeros quoted from R pages.

Verifier (`.runs/2026-12-27-debt-zero-hotfix-verify.md`): 0 served-wrong. Textron 3,680M = 2,777 + 903 (0001104659-17-010809 R4); the group liabilities tie to the consolidated. All 4 zeros are right, and 6 sampled holds are right (NBHC and CIK 1848275 would have been wrong at 0).

Approver run of test_debt_completeness_gate.py and test_debt_primary_facts.py: 36 passed. Mutations:
- an absent fact read as a dash again: caught (2);
- group columns not required to add up: caught (1).

Conditions:
1. Find out whether 436406c1f's zeros were SERVED live, and when, and record it. If any reached the site, the 93 cells go in the incident note with their exposure window.
2. Every future data-changing review samples the cells whose served value becomes 0 or blank, as its own stratum. (Lesson recorded in mind.)
3. On X265: the 4 "—" printed in the 10-K but empty on the R page, and structured notes payable counted as debt, as said.

Verdict: PASS. Merge first.

## X265 debt placement: head b1fba1206 (approver, 2026-12-27): PASS, with one hold condition

work/de/x265-debt-placement, stacked on the zero hotfix. CI 52019850748 green, mypy clean, merges cleanly.

Evidence:
- verify-3 (832a5ba6d): 0 served-wrong.
  - The zero stratum was 8 of 8 RIGHT (face dash, no members, liabilities tie, debt note confirms none).
  - Fixes RIGHT: Ford, BK, Omega, Cytokinetics, Textron (DERIVED), Synchrony FY2013-15. 4 of 4 random changes right.
  - Diff vs main: 101 cells (41 blank→0, 49 blank→value, 11 changed, 0 →blank).
- verify-4 (b1fba1206):
  - NBHC FY2020 = 0 is DERIVED "excludes repurchase agreements", under the standing repo ruling (total_debt.py REPO, Dhairya 2026-11-14 d). RIGHT: liabilities enumerated and tied (5,676,232 + 22,897 + 140,130 = 5,839,259); Note 13 says no FHLB borrowings.
  - CIK 1848275 structured notes 6,139,179 are held as `structured_note_unclassified`. RIGHT.
- Approver run of the debt placement, primary facts, face dash, royalty and completeness-gate tests: 90 passed.

Condition: CIK 1848275 "Payable to customers – a related party" (880,336 ×2; 646,325) is a KNOWN-WRONG served value, the same as main. A displayed cell must be correct or carry a visible reason, so hold it now (one cell.hold, reason not_debt_pending_x270) rather than leave it served until X270. Likewise hold MannKind FY2022 if its served value is known wrong. The Dominion and Ameriprise missed totals (blank, not wrong) wait for X270.

Verdict: PASS for merge once the hold is in. The hold is safe side and needs no re-review beyond the diff.

### X265 head 523889fe3: hold condition MET, PASS (approver, 2026-12-27)

Diff vs b1fba1206, read by the approver: 3 files, +39 -1.
- Two cell.hold rows with reason `not_debt_pending_x270`: CIK 1848275 total_debt 2025-03-31 and 2026-03-31 (a customer payable, not debt; doc 02 l.235), and MannKind total_debt FY2022 (short of the 39,264K Midcap facility).
- The hold-reason regex now allows digits.
- A mutation-checked test asserts the holds. CI green.

## X270 debt follow-ups: head 6eafb6a82 (approver, 2026-12-27): PASS for merge, two serve conditions

work/de/x270-debt-followups, stacked on X265. CI green, mypy clean.

What it changes:
- CIK 1848275: customer payables are no longer debt. 2025-03-31 goes blank with its reason; 2026-03-31 serves 637,755 (face promissory notes only). This replaces the not_debt_pending_x270 hold.
- MannKind FY2019-22 includes the Midcap loan.
- Dominion FY2018 35,175M.
- Repo netting: when the debt note itemizes repos inside a face borrowings line and the signed parts sum to the line, the line less repos serves DERIVED, badged "excludes repurchase agreements"; otherwise it holds. Covers Ameriprise, Peoples and Dime.
- Face borrowing lines are claimed by place and caption, never rejected for their tag. Covers Banner FY2019 569,304K vs main 237,778K, Lincoln short- plus long-term, and VICI FY2017.

Evidence:
- verify-1 and verify-2 wrongs fixed; verify-3: every changed cell RIGHT, regressions identical, no new zeros.
- Approver run of the debt placement, primary facts, face dash and royalty tests plus test_cell_hold_not_debt_x270: 115 passed.

Ruling on the open point: Peoples FY2018 "Other (4)", federal funds purchased, is not debt under the standing ruling (total_debt.py REPO, Dhairya 2026-11-14 d: FederalFundsPurchased, repos and securities loaned are secured funding, never debt). 414,644K is right; 414,640K would be wrong.

Serve conditions:
1. Claiming face lines by place and caption widens what counts as debt. Post the population diff (cells changed, blank→value, value→blank, →0, by company) with a blank and zero stratum. Have a verifier read 10 caption-claimed cells at companies outside the fixtures, including at least 3 non-bank captions, for a false claim (a non-debt line read as borrowings). More than 1 wrong stops the serve.
2. Read the untested years: the other Lincoln, VICI and Banner years, and Dime FY2024's 50,000 other borrowings, at 1 cell each.

Verdict: PASS for merge. Serve after conditions 1 and 2.

### X270: PASS on 6eafb6a82 WITHDRAWN (approver, 2026-12-27)

The caption-claim population diff (`.runs/2026-12-27-x270-caption-claim-diff.csv`: 74 rows at 10 companies, 0 to blank or zero) found 6 WRONG cells, FILING-CHECKED. DY (4) and HALO (2) added accrued insurance or other long-term liabilities, because the claim read the XBRL element label ("Long-term debt") instead of the printed face caption.

Merge is held. The new head must:
- claim by the printed R-page caption only;
- carry fixtures DY and HALO (a non-debt line is never claimed) and Banner (FHLB still claimed);
- identify Peoples' "Other (4)" from the note text, or hold it. Fed funds stay non-debt under 2026-11-14 d.

Then the approver re-reviews, and serve condition 1's 10-cell caption sample runs on the new head.

### X270 re-review: head e89d5078c (approver, 2026-12-27): PASS for merge, serve after the running verifier

CI green. Branch-only commits since the withdrawn 6eafb6a82 (the rest is main): ec9686a68, 32722d2c4, e89d5078c.
- A face line is claimed by place only when the primary document's printed caption (rules/printed_caption.csv, 42 read by face_caption.py) is a borrowing caption. An unread caption holds (`face_caption_not_read`); the XBRL label is never used. DY (4) and HALO (2) are no longer claimed.
- PEBO FY2018 is HELD: Note 8's "Other" mixes federal funds, discount-window advances and debt costs with no split of the (4).
- Federal funds purchased are out of total_debt even when nested in borrowings. The badge names both exclusions. Doc 02 row 3d1504d32 (Dhairya, 2026-12-27) matches the standing 2026-11-14 d ruling.
- Approver run of the debt primary-facts, placement and face-dash tests: 111 passed. Mutations:
  - the XBRL label used as the caption: caught (7);
  - an unread caption claimed instead of held: caught (1).

Population diff: 69 rows at 9 companies. 60 changed (21 bank, 39 non-bank), 9 newly served (non-bank), 0 served→blank, 0 →0. The earlier file had missed VICI FY2017.

Serve gate (condition 1 and 2 as before): the verifier already running on this head must read 10 caption-claimed cells outside the fixtures (at least 3 non-bank), the other Lincoln, VICI and Banner years, and Dime FY2024's 50,000. More than 1 wrong stops the serve. Given 39 non-bank changes, at least 5 of the 10 are non-bank.
