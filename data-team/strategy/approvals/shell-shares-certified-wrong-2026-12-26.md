# FAIL: four certified shells carry a wrong shares_outstanding (2026-12-26)

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Each of these certificates (2026-12-21) certified a shares_outstanding FY2025 cell that the filing contradicts. Under the per-cell rule (condition A), an unchanged certified cell that is wrong falsifies the sample: the verdict is FAIL for the whole company (reason certified_cell_wrong).

| ticker | certificate | served (certified) | filing | cause |
|---|---|---|---|---|
| CCXI | CCXI-5f9a93c75f6d | 14,300,000 | 55,700,000 (0001213900-26-034863) | redeemable Class A missing (no TemporaryEquitySharesOutstanding tag) |
| MMTX | MMTX-02c9f0dc723a | 1,928,100 | 8,828,100 (0001493152-26-006447) | redeemable Class A missing |
| SVAQ | SVAQ-bf3d0823b62a | 8,290,900 | 28,290,900 (0001213900-26-037552) | redeemable Class A missing |
| MKLY | MKLY-6bd8733e4067 | 24,895,603 | 24,344,353 (0001213900-26-021733 R3/R4: 17,250,000 + 551,250 + 6,543,103) | 551,250 counted twice through ClassAOrdinarySharesIncludingSubjectToPossibleRedemption |

Evidence:
- The served values were checked against the certified coverage files on main.
- The filing values are FILING-CHECKED by the preparer (`.runs/2026-12-26-temp-equity-certified-short-counts.md`, on the founder's Mac).
- The approver re-read SVAQ directly. Its R3 shows 20,000,000 Class A shares subject to possible redemption, which is exactly the gap. The others are consistent: MMTX's gap is 6,900,000 and CCXI's is 41,400,000.

Each was a full census (n = 7 or 8), so the original reading of this cell was wrong. Recorded with errors = 1.

Not yet done: invalidating these certificates' cells in analytics.display_cell_certificate is a production write and needs the founder's typed words. Until then registry_check reports NOT_PASS for these four, which is intended.

Re-certification needs the temp-equity ruling (work/fsn/temp-equity-ruling) served for MMTX and SVAQ, a CCXI fix (no temp-equity share tag), and an MKLY class-sum fix.

Also open: AEXA and RNGT are certified with shares_outstanding HIDDEN although tagged counts seem to exist. That is DATA-INFERRED and not acted on; the preparer is filing-checking it.

## Addendum: AEXA and RNGT FAIL (hidden but printed), 2026-12-26

Both certificates show shares_outstanding FY2025 as HIDDEN_ROW structural_not_presented, yet the filing prints the counts. A hidden-but-printed cell is a hidden-row FAIL, as with ALOV.

| ticker | certificate | filing (shares outstanding 2025-12-31) |
|---|---|---|
| AEXA | AEXA-7380d9f38e00 | 34,500,000 redeemable Class A + 175,000 Class A + 14,785,714 Class B = 49,460,714 (0001193125-26-130528; R3 parenthetical, R6 equity statement) |
| RNGT | RNGT-391987109743 | 23,000,000 redeemable Class A + 660,000 Class A + 7,666,667 Class B = 31,326,667 (0001193125-26-122347; R3, R5) |

- RNGT: the approver re-read R3 directly through the shared limiter. It prints TemporaryEquitySharesOutstanding 23,000,000, and Class A 660,000 and Class B 7,666,667 outstanding.
- AEXA: FILING-CHECKED by the preparer (`.runs/2026-12-26-aexa-rngt-shares-check.md`).
- The DB cell invalidation for these two also needs the founder's typed words.
- The fix: the shares resolver sums the parenthetical classes (temp-equity branch), plus a recheck of every certified company hidden structural_not_presented on shares_outstanding.

## Addendum 2: GIX and HCIC FAIL (total_debt hidden although a loan is printed), 2026-12-26

The preparer filing-checked all 13 certified cells of each company (`.runs/2026-12-26-gix-hcic-filing-check.md`, 16 SEC requests). shares_outstanding is right at both: GIX 7,679,427 and HCIC 10,692,515. In each, one cell is hidden as not presented although the filing prints it:

| ticker | certificate | cell | filing |
|---|---|---|---|
| GIX | GIX-* (registry row 2026-12-21) | total_debt FY2025 HIDDEN | R2 "Related party loan" 100,000 (Note 4, sponsor promissory note; custom tag gix_RelatedPartyLoan), 0001193125-26-134550 |
| HCIC | HCIC-* (registry row 2026-12-21) | total_debt FY2025 HIDDEN | R2 "Promissory note - related party" 16,000 (Note 5; NotesPayableCurrent with a related-party member only), 0001493152-26-013683 |

Ruling:
- A loan or promissory note payable is borrowing. doc 02 excludes neither related-party nor non-interest-bearing notes from total_debt, so "not presented" is false. That is a hidden-row FAIL, as with ALOV.
- If a later definition ruling excludes sponsor notes from total_debt, the cell should still show 0 or "none by definition" with that reason, not "not presented". The fix is the total-debt-classes branch (work/de/total-debt-classes, X238), with GIX and HCIC as fixtures.
- GIX current_liabilities, hidden: NOT a FAIL. The face prints the caption but no subtotal, and the 175,592 is only implied by the working-capital deficit. The printed-total rule does not oblige us to serve an unprinted subtotal. A derived value with a derived badge would be acceptable at re-certification.
- Evidence: preparer FILING-CHECKED. The approver re-read HCIC R2 through the shared limiter (the fetch finished late): under Current liabilities, Related Party [Member], it prints "Promissory note - related party $ 16,000".
- Headline: 0 / 4797. DB invalidation of all eight (CCXI, MMTX, SVAQ, MKLY, AEXA, RNGT, GIX, HCIC) needs the founder's typed words.

## DB invalidation applied, 2026-12-26

The founder typed "all approved" in the approver's session, answering the question "Approve invalidating these 104 certificate cells of CCXI, MMTX, SVAQ, MKLY, AEXA, RNGT, GIX and HCIC?". It was applied as one transaction: analytics.display_cell_certificate set invalidated_at = now() and invalidated_reason = 'certified_cell_wrong' on the valid cells of exactly these certificates. A guard aborted the transaction unless exactly 104 rows changed.

AEXA 7380d9f38e00, CCXI 5f9a93c75f6d, GIX 045c874f1d4c, HCIC ecab537fe8b2, MKLY 6bd8733e4067, MMTX 02c9f0dc723a, RNGT 391987109743, SVAQ bf3d0823b62a.

Result, read back: 13 withdrawn and 0 valid for each of the eight, 104 rows in all. Nothing else changed.
